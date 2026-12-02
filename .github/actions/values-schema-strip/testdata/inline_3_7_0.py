import json, sys
path, keys = sys.argv[1], {k.strip() for k in sys.argv[2].split(",") if k.strip()}
NAMES = {"properties", "patternProperties", "$defs", "definitions", "dependentSchemas"}
DATA = {"default", "const", "enum", "examples"}
removed = 0
def walk(node, is_names=False):
    global removed
    if isinstance(node, list):
        return [walk(x) for x in node]
    if not isinstance(node, dict):
        return node
    out = {}
    for k, v in node.items():
        if not is_names and k in keys:
            removed += 1
            continue
        out[k] = v if (not is_names and k in DATA) else walk(v, not is_names and k in NAMES)
    return out
try:
    raw = open(path, encoding="utf-8").read()
    new = walk(json.loads(raw))
except (OSError, ValueError) as e:
    print("::error::values_schema_strip: cannot read %s as JSON: %s. Nothing is packaged or pushed." % (path, e))
    sys.exit(1)
text = json.dumps(new, indent=2, ensure_ascii=False) + "\n"
json.loads(text)
open(path, "w", encoding="utf-8").write(text)
print("values_schema_strip: %s removed %d occurrence(s) of [%s]: %d -> %d bytes" % (path, removed, ", ".join(sorted(keys)), len(raw.encode("utf-8")), len(text.encode("utf-8"))))
