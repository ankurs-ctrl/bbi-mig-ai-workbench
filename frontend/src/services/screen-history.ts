/**
 * Which screen (path) the app last showed. The app shell records each screen once it
 * is shown, so while a new screen renders for the first time this still names the
 * screen the user came from.
 */
let shownScreen: string | null = null;
const listeners = new Set<(path: string) => void>();

export function recordShownScreen(path: string): void {
  if (path === shownScreen) return;
  shownScreen = path;
  listeners.forEach((listener) => {
    try {
      listener(path);
    } catch {
      /* Listeners cannot break navigation. */
    }
  });
}

/** Read during a screen's first render: the screen shown before it. */
export function screenShownBefore(): string | null {
  return shownScreen;
}

export function onScreenShown(listener: (path: string) => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}
