import os, json

with open("./classname_mappings.json", 'r') as fp:
    data = json.load(fp)

def load_json(path : str, default):
    if not os.path.exists(path):
        return default
    with open(path, 'r') as fp:
        return json.load(fp)

def generate(data : dict, version : int, branch : str):
    print(f"Generating for version {version}")
    final = {}
    dump = load_json(f"./webpack/{version}.{branch}.json", {})
    # Class names Steam's own CSS uses as plain classes; translating them would move a theme's rule off them.
    literal = set(load_json(f"./webpack-literals/{version}.{branch}.json", []))
    # A class this build exports is a current class; as an older name of another property it would move
    # a theme's rule off it. Twin modules with identical CSS can swap classes between builds.
    current_classes = {value for module in dump.values() for value in module.values()
                       if isinstance(value, str) and value and not value[0].isnumeric() and " " not in value}
    present = {}
    values = {}

    for module_id in data["module_mappings"]:
        module = data["module_mappings"][module_id]
        current = dump.get(module["ids"].get(str(version)), {})

        for classname_id in module["classname_mappings"]:
            key = f"{module_id}_{classname_id}"
            if key not in final:
                final[key] = []

            items = sorted(module["classname_mappings"][classname_id].items(), key=lambda x: int(x[0]))
            values[key] = {v for _, v in items}

            module_name = module["name"] if module["name"] is not None else f"_{module_id}"

            stable_ids = [
                f"_{module_id}_{classname_id}",
                f"{module_name}_{classname_id}"
            ]

            for stable_id in stable_ids:
                if stable_id not in final[key]:
                    final[key].append(stable_id)

            for i, (k, v) in enumerate(items):
                if v not in final[key] and int(k) <= version:
                    final[key].append(v)

            for i, (k, v) in enumerate(items):
                if v not in final[key]:
                    final[key].insert(len(final[key]) - 1, v)

            # A beta build can have a lower number than the stable build without being part of it,
            # so the number order above can end on the other branch's class. This branch's dump is the truth.
            value = current.get(classname_id)
            present[key] = value is not None
            if value in final[key]:
                final[key].remove(value)
                final[key].append(value)

    # A property can move to another module when a module splits; its class history then continues in the
    # other module's list. Continue the old list there when exactly one current list holds its last class.
    by_name = {}
    for key in final:
        by_name.setdefault(key.split("_", 1)[1], []).append(key)
    for key, items in final.items():
        if present[key] or items[-1] not in values[key]:
            continue
        moved = [other for other in by_name[key.split("_", 1)[1]]
                 if other != key and present[other] and items[-1] in final[other][:-1]]
        if len(moved) == 1:
            target = final[moved[0]]
            items.extend(x for x in target[target.index(items[-1]) + 1:] if x not in items)
            if items[-1] != target[-1]:
                items.remove(target[-1])
                items.append(target[-1])

    for key in final:
        final[key] = [x for x in final[key][:-1] if x not in literal and x not in current_classes] + final[key][-1:]

    return final

def latest(branch : str) -> int:
    # classname_mappings.json stores one type per timestamp, so a stable/beta pair on the same
    # client loses a branch there; the dump files are the authoritative per-branch versions.
    return max(int(x.split(".")[0]) for x in os.listdir("./webpack") if x.endswith(f".{branch}.json"))

last_beta = latest("beta")
last_stable = latest("stable")

beta = generate(data, last_beta, "beta")
stable = generate(data, last_stable, "stable")

with open("./beta.json", 'w') as fp:
    json.dump(beta, fp)

with open("./stable.json", 'w') as fp:
    json.dump(stable, fp)
