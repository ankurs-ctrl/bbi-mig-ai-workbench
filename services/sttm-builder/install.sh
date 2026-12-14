#!/bin/sh

set -e

# Docker-friendly environment variables
DOCKER_ENV=${DOCKER_ENV:-""}
SKIP_PATH_PROMPT=${SKIP_PATH_PROMPT:-""}
NON_INTERACTIVE=${NON_INTERACTIVE:-""}

# Detect if running in Docker
if [ -f /.dockerenv ] || [ -n "$DOCKER_ENV" ]; then
    NON_INTERACTIVE=1
    SKIP_PATH_PROMPT=1
fi

BINARY_NAME="cortex"

# Determine S3 bucket based on channel (dev uses dev bucket, others use prod)
CHANNEL="${CORTEX_CHANNEL:-stable}"
if [ "$CHANNEL" = "dev" ]; then
    S3_BUCKET="sfc-repo-dev-eng.snowflakecomputing.com"
    S3_PROTOCOL="http"
else
    S3_BUCKET="sfc-repo.snowflakecomputing.com"
    S3_PROTOCOL="https"
fi

S3_PREFIX="cortex-code-cli/a4643c4278"
ALL_VERSIONS_INSTALL_DIR="${HOME}/.local/share/cortex"
BIN_DIR="${HOME}/.local/bin"
TEMP_DIR=$(mktemp -d)

cleanup() {
    [ -d "$TEMP_DIR" ] && rm -rf "$TEMP_DIR"
}

trap cleanup EXIT

print_success() { echo "✓ $1"; }
print_error() { echo "Error: $1" >&2; }

get_stable_version() {
    # Support CORTEX_CHANNEL env var for selecting release channel
    # Valid values: stable (default), dev, beta, ts
    local channel="${CORTEX_CHANNEL:-stable}"
    local version_url="${S3_PROTOCOL}://${S3_BUCKET}/${S3_PREFIX}/${channel}_version.txt"

    # Use `if !` guard: in dash (/bin/sh on most Linux distros),
    # `local var=$(cmd)` swallows the exit code, and bare `var=$(cmd)`
    # triggers `set -e` before error handling runs. `if` is exempt from both.
    local version
    if ! version=$(curl -fsSL "$version_url" 2>&1); then
        print_error "Failed to fetch ${channel} version from $version_url"
        print_error "$version"
        print_error "Make sure CORTEX_CHANNEL is set to a valid value: stable, dev, or beta"
        exit 1
    fi

    echo "$version" | tr -d '[:space:]'
}

url_encode() {
    local string="$1"
    echo "$string" | sed 's/+/%2B/g'
}

s3_version_dir() {
    local encoded_version=$(url_encode "$1")
    echo "${S3_PROTOCOL}://${S3_BUCKET}/${S3_PREFIX}/${encoded_version}/"
}

get_platform_info() {
    local os=$(uname -s | tr '[:upper:]' '[:lower:]')
    local arch=$(uname -m | tr '[:upper:]' '[:lower:]')

    case "$arch" in
        x86_64|amd64) arch="amd64" ;;
        aarch64|arm64) arch="arm64" ;;
    esac

    echo "${os} ${arch}"
}

parse_manifest_json() {
    local json_content=$1
    local os=$2
    local arch=$3

    if command -v jq > /dev/null 2>&1; then
        local tar_name=$(echo "$json_content" | jq -r ".packages.${os}.${arch}.name")
        local checksum=$(echo "$json_content" | jq -r ".packages.${os}.${arch}.checksum")
        echo "${tar_name} ${checksum}"
    else
        # Fallback: parse JSON manually
        # Extract tar name: look for pattern "name": "xxx.tar.gz"
        local tar_name=$(echo "$json_content" | grep -o '"name"[[:space:]]*:[[:space:]]*"[^"]*\.tar\.gz"' | grep -o '"[^"]*\.tar\.gz"' | tr -d '"' | grep "${os}-${arch}" | head -1)
        # Extract checksum: look for pattern "checksum": "xxx"
        local checksum=$(echo "$json_content" | grep -A2 "\"${tar_name}\"" | grep -o '"checksum"[[:space:]]*:[[:space:]]*"[^"]*"' | cut -d'"' -f4 | head -1)
        echo "${tar_name} ${checksum}"
    fi
}

download_manifest() {
    local version=$1
    local manifest_url="$(s3_version_dir "$version")manifest.json"

    # Use `if !` guard to avoid both the dash `local` exit-code bug and
    # `set -e` killing the script before the error message is printed.
    local result
    if ! result=$(curl -fsSL "$manifest_url" 2>&1); then
        print_error "Failed to download manifest from $manifest_url"
        print_error "$result"
        return 1
    fi

    echo "$result"
}

show_spinner() {
    local pid=$1
    local message=$2
    local i=0

    while kill -0 $pid 2>/dev/null; do
        case $((i % 10)) in
            0) local char='⠋' ;;
            1) local char='⠙' ;;
            2) local char='⠹' ;;
            3) local char='⠸' ;;
            4) local char='⠼' ;;
            5) local char='⠴' ;;
            6) local char='⠦' ;;
            7) local char='⠧' ;;
            8) local char='⠇' ;;
            9) local char='⠏' ;;
        esac
        printf '\r%s %s' "$char" "$message"
        i=$((i + 1))
        sleep 0.1
    done
}

run_with_spinner() {
    local message=$1
    local success_message=$2
    local error_message=$3
    shift 3

    local err_file
    err_file=$(mktemp)

    # Suppress stdout but capture stderr for error reporting
    "$@" > /dev/null 2>"$err_file" &
    local cmd_pid=$!
    show_spinner $cmd_pid "$message"
    wait $cmd_pid
    local exit_code=$?

    if [ $exit_code -eq 0 ]; then
        rm -f "$err_file"
        printf '\r\033[K%s\n' "$(print_success "$success_message")"
        return 0
    else
        if [ -s "$err_file" ]; then
            cat "$err_file" >&2
        fi
        rm -f "$err_file"
        printf '\r\033[K%s\n' "$(print_error "$error_message (exit code: $exit_code)")"
        return $exit_code
    fi
}

check_dependencies() {
    if ! command -v tar > /dev/null 2>&1; then
        print_error "tar is required but not installed"
        exit 1
    fi

    if ! command -v curl > /dev/null 2>&1; then
        print_error "curl is required but not installed"
        exit 1
    fi
}

download_package() {
    local tar_url=$1
    local rc=0
    cd "$TEMP_DIR"
    # Do not use `if curl; then ...; fi; rc=$?` — in bash/sh, $? after a failed `if` condition is not
    # the failing command's exit status, so we would lose the real curl code (and mis-handle retries).
    curl -fL --progress-bar "$tar_url" -o package.tar.gz
    rc=$?
    if [ "$rc" -eq 0 ]; then
        return 0
    fi
    # If curl failed before writing a usable file, retry over HTTP/1.1 (some proxies mishandle HTTP/2).
    # If a full tarball is already on disk, do not re-fetch: a second curl could overwrite a good file
    # with a partial download when the connection resets after 100% (corporate proxy teardown).
    if [ ! -f package.tar.gz ] || [ ! -s package.tar.gz ]; then
        echo "" >&2
        echo "Retrying download over HTTP/1.1..." >&2
        curl -fL --http1.1 --progress-bar "$tar_url" -o package.tar.gz
        return $?
    fi
    return "$rc"
}

verify_checksum() {
    local file=$1
    local expected=$2
    local actual=""

    # Use shasum if available (macOS), otherwise fall back to sha256sum (Linux)
    if command -v shasum > /dev/null 2>&1; then
        actual=$(shasum -a 256 "$file" | awk '{print $1}')
    elif command -v sha256sum > /dev/null 2>&1; then
        actual=$(sha256sum "$file" | awk '{print $1}')
    else
        print_error "Neither shasum nor sha256sum command found"
        return 1
    fi

    if [ "$actual" != "$expected" ]; then
        print_error "Checksum mismatch: expected $expected, got $actual"
        return 1
    fi
    return 0
}

extract_package() {
    local tar_basename=$1
    cd "$TEMP_DIR"
    tar -xzf package.tar.gz 2>&1
    rm package.tar.gz

    # Find extracted directory
    local extracted_dir=$(find . -maxdepth 1 -type d ! -name '.' | head -n 1)
    if [ -z "$extracted_dir" ]; then
        print_error "No directory found in extracted archive"
        return 1
    fi
    extracted_dir=${extracted_dir#./}

    # Verify binary exists
    if [ ! -f "$extracted_dir/$BINARY_NAME" ]; then
        print_error "Binary '$BINARY_NAME' not found in extracted directory '$extracted_dir'"
        return 1
    fi

    # Rename to match tar basename if different
    if [ "$extracted_dir" != "$tar_basename" ]; then
        mv "$extracted_dir" "$tar_basename"
    fi
}

download_and_extract() {
    local version=$1

    # Use `if !` to properly catch download_manifest failures in dash with set -e.
    # print_error inside download_manifest already shows the detailed error to stderr.
    local manifest_json
    if ! manifest_json=$(download_manifest "$version"); then
        print_error "Failed to download manifest"
        exit 1
    fi

    # Get platform info
    local platform_info=$(get_platform_info)
    os_name=$(echo "$platform_info" | cut -d' ' -f1)
    arch=$(echo "$platform_info" | cut -d' ' -f2)

    # Parse manifest to get tar name and checksum
    local manifest_data=$(parse_manifest_json "$manifest_json" "$os_name" "$arch")
    tar_name=$(echo "$manifest_data" | cut -d' ' -f1)
    expected_checksum=$(echo "$manifest_data" | cut -d' ' -f2)

    if [ -z "$tar_name" ] || [ -z "$expected_checksum" ] || [ "$tar_name" = "null" ] || [ "$expected_checksum" = "null" ]; then
        print_error "Cortex Code is not available for your platform: ${os_name}-${arch}"
        exit 1
    fi

    # Download tar file
    local encoded_tar_name=$(url_encode "$tar_name")
    local tar_url="$(s3_version_dir "$version")${encoded_tar_name}"
    echo "Downloading Cortex Code..."
    # With set -e, a failing bare `download_package` would exit before checksum. Use `||` so we
    # always verify the manifest SHA-256; curl may exit non-zero after a full payload (e.g. HTTP/2
    # stream error 92) when a proxy closes the connection uncleanly.
    local curl_exit=0
    download_package "$tar_url" || curl_exit=$?

    if ! verify_checksum "$TEMP_DIR/package.tar.gz" "$expected_checksum"; then
        print_error "Checksum verification failed"
        exit 1
    fi

    printf '\033[1A\033[2K\033[1A\033[2K'
    if [ "$curl_exit" -ne 0 ]; then
        echo "\033[93mNote: curl exited with $curl_exit after the transfer; checksum matched, continuing.\033[0m" >&2
    fi
    print_success "Downloaded Cortex Code successfully"

    local tar_basename="${tar_name%.tar.gz}"
    run_with_spinner "Extracting Cortex Code..." "Extracted Cortex Code successfully" "Failed to extract Cortex Code" extract_package "$tar_basename"
    if [ $? -ne 0 ]; then
        exit 1
    fi

    # Export for install_binary
    export TAR_BASENAME="$tar_basename"
}

install_binary() {
    local tar_basename=$1
    local version=$2
    local install_dir="${ALL_VERSIONS_INSTALL_DIR}/${version}"

    mkdir -p "$BIN_DIR"

    # Remove existing installation for this version only
    if [ -d "$install_dir" ]; then
        rm -rf "$install_dir"
    fi

    mkdir -p "$ALL_VERSIONS_INSTALL_DIR"
    mv "$TEMP_DIR/$tar_basename" "$install_dir"

    # Check if this is a Node.js-based distribution (TypeScript build)
    if [ -f "$install_dir/dist/index.js" ]; then
        echo "Detected Node.js-based distribution, creating wrapper script..."

        # Check if Node.js is available
        if ! command -v node > /dev/null 2>&1; then
            print_error "Node.js is required for this version but not installed"
            print_error "Please install Node.js v18 or higher from https://nodejs.org/"
            exit 1
        fi

        # Check Node.js version
        NODE_VERSION=$(node --version | cut -d'v' -f2 | cut -d'.' -f1)
        if [ "$NODE_VERSION" -lt 18 ]; then
            print_error "Node.js v18 or higher is required (found v$(node --version))"
            exit 1
        fi

        # Create wrapper script
        cat > "$BIN_DIR/$BINARY_NAME" << EOF
#!/bin/sh
# Cortex Code TypeScript wrapper script
INSTALL_DIR="${install_dir}"

if ! command -v node > /dev/null 2>&1; then
    echo "Error: Node.js is required to run Cortex Code (TypeScript version)" >&2
    echo "Please install Node.js v18 or higher from https://nodejs.org/" >&2
    exit 1
fi

exec node "\$INSTALL_DIR/dist/index.js" "\$@"
EOF
        chmod +x "$BIN_DIR/$BINARY_NAME"
    else
        # Python-based distribution, use symlink
        chmod +x "$install_dir/$BINARY_NAME"
        rm -f "$BIN_DIR/$BINARY_NAME"
        ln -sf "$install_dir/$BINARY_NAME" "$BIN_DIR/$BINARY_NAME"
    fi

    # Smoke-test the binary: verify it can at least start.
    # Capture stderr so we can surface dynamic-linker or loader errors.
    local smoke_err
    smoke_err=$(mktemp)
    if ! "$BIN_DIR/$BINARY_NAME" --help > /dev/null 2>"$smoke_err"; then
        # Check if this is a loader/linker error (fatal) vs a normal non-zero exit
        if grep -qiE '(GLIBC|GLIBCXX|cannot open shared object|Exec format error)' "$smoke_err" 2>/dev/null; then
            print_error "Binary is not compatible with this system:"
            cat "$smoke_err" >&2
            rm -f "$smoke_err"
            return 1
        fi
        # Non-fatal: some binaries exit non-zero for --help, that's OK
    fi
    rm -f "$smoke_err"
}

check_path() {
    case ":$PATH:" in
        *":$BIN_DIR:"*) return 0 ;;
        *) return 1 ;;
    esac
}

suggest_path_update() {
    if check_path; then
        return
    fi

    # Skip PATH prompt if requested
    if [ -n "$SKIP_PATH_PROMPT" ]; then
        echo "Skipping PATH configuration (SKIP_PATH_PROMPT is set)"
        return
    fi

    local shell_name=$(basename "$SHELL")
    local config_file=""
    local show_manual_instructions=0

    case "$shell_name" in
        zsh) config_file="$HOME/.zshrc" ;;
        bash) config_file="${HOME}/$( [ -f "$HOME/.bash_profile" ] && echo .bash_profile || echo .bashrc )" ;;
        fish) config_file="$HOME/.config/fish/config.fish" ;;
        *) config_file="" ;;
    esac

    if [ -n "$config_file" ]; then
        # Determine prompt message based on whether file exists
        if [ -f "$config_file" ]; then
            printf '\033[93m%s is not in your PATH but must be to use Cortex Code. Would you like to add this? [\033[1;32my\033[0m/\033[1;31mN\033[0m]\033[0m ' "$BIN_DIR"
        else
            printf '\033[93m%s is not in your PATH but must be to use Cortex Code. Would you like to create %s and add this? [\033[1;32my\033[0m/\033[1;31mN\033[0m]\033[0m ' "$BIN_DIR" "$config_file"
        fi
        # Read from tty to avoid skipping the prompt if stdin is redirected (e.g. curl ... | sh).

        if [ -n "$NON_INTERACTIVE" ]; then
            echo "N (non-interactive mode)"
            REPLY="N"
        else
            read -r REPLY < /dev/tty
        fi

        if [ "$REPLY" = "y" ] || [ "$REPLY" = "Y" ]; then
            # Create parent directory if needed (e.g., for fish config)
            config_dir=$(dirname "$config_file")
            if [ ! -d "$config_dir" ]; then
                mkdir -p "$config_dir"
            fi
            {
                echo ""
                echo "# Added by the Cortex Code installer."
                [ "$shell_name" = "fish" ] && echo "fish_add_path $BIN_DIR" || echo "export PATH=\"$BIN_DIR:\$PATH\""
            } >> "$config_file"
            if [ -f "$config_file" ]; then
                print_success "Updated $config_file to configure your PATH"
            else
                print_success "Created $config_file to configure your PATH"
            fi
            echo ""
            printf '\033[1;36mRun \047\033[1;32msource %s\033[1;36m\047 or restart your shell to update your PATH\033[0m\n' "$config_file"
        else
            show_manual_instructions=1
        fi
    else
        show_manual_instructions=1
    fi

    if [ $show_manual_instructions -eq 1 ]; then
        echo ""
        echo "\033[1;36mTo use Cortex Code, you'll need to add the following line to your shell configuration or, for temporary use, run it directly:\033[0m"
        if [ "$shell_name" = "fish" ]; then
            echo ""
            echo "    \033[1;32mfish_add_path $BIN_DIR\033[0m"
            echo ""
        else
            echo ""
            echo "    \033[1;32mexport PATH=\"$BIN_DIR:\$PATH\"\033[0m"
            echo ""
        fi
    fi
}

main() {
    check_dependencies

    # Show which channel is being used
    local channel="${CORTEX_CHANNEL:-stable}"
    if [ "$channel" != "stable" ]; then
        echo "\033[1;36mInstalling from \033[1;33m${channel}\033[1;36m channel\033[0m"
    fi

    # Use `if !` to catch get_stable_version failures (it already prints details to stderr).
    local version
    if ! version=$(get_stable_version); then
        exit 1
    fi
    if [ -z "$version" ]; then
        print_error "Failed to determine the latest version of Cortex Code"
        exit 1
    fi

    download_and_extract "$version"

    run_with_spinner "Installing Cortex Code..." "Installed Cortex Code \033[1;96mv$version\033[0m successfully" "Installation failed" install_binary "$TAR_BASENAME" "$version"
    if [ $? -ne 0 ]; then
        exit 1
    fi

    suggest_path_update

}

main
