"""Strict JSON boundaries shared by Auto-map and VARIANT parameters."""
import hashlib
import json


def load_json(text):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate_json_field")
            result[key] = value
        return result

    def invalid(value):
        raise ValueError("nonfinite_json")

    return json.loads(text, object_pairs_hook=unique, parse_constant=invalid)


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(encoded(value).encode("utf-8")).hexdigest()


def variant_parameter(value):
    """Bind this exact string through PARSE_JSON(?); never interpolate JSON into SQL."""
    return encoded(value)
