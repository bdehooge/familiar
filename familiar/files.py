"""Reading and writing the JSON files people edit by hand: forgiving to read, safe to write."""
import json, os, time


def read_json(path):
    """The JSON object in path. {} when the file is missing or empty; ValueError when it can't be understood."""
    try:
        with open(path, encoding="utf-8-sig") as f:
            text = f.read()
    except FileNotFoundError:
        return {}
    if not text.strip():
        return {}
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("expected { ... } at the top level")
    return data


def replace(src, dst):
    """os.replace with a short retry: on Windows it fails while another program has the file open."""
    for i in range(20):
        try:
            return os.replace(src, dst)
        except PermissionError:
            if i == 19:
                raise
            time.sleep(0.025)


def write_json(path, data):
    """Write to a temporary file first, so a failed write can never damage the original."""
    path = os.path.realpath(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = "%s.%d.tmp" % (path, os.getpid())
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
