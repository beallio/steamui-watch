import json
from datetime import UTC, datetime
from pathlib import Path

BRANCHES = ('stable', 'beta')


def load(path: Path):
    with path.open(encoding='utf-8') as fp:
        return json.load(fp)


def branch_versions(versions, branch):
    return {v for v, branches in versions.items() if branch in branches}


def closest(history, version, same):
    # CSS Loader checks exact string keys before consulting the branch.
    if version in history:
        return version
    for key in sorted(history, key=int, reverse=True):
        if key in same and int(key) < int(version):
            return key
    return None


def is_class(value):
    return isinstance(value, str) and bool(value) and not value[0].isnumeric() and ' ' not in value


def resolve(data, version, branch, fork_rules: bool) -> dict[str, str]:
    same = branch_versions(data['versions'], branch)
    root = closest(data['versions'], version or '99999999999999', same)
    if root is None:
        raise ValueError(f'No matching {branch} version for {version}')

    aliases = {}
    literals = data['literals']
    if root in same:
        own = literals.get(f'{root}.{branch}', [])
    else:
        # An exact root can be a build of the other branch only; use that build's list.
        own = next((literals[key] for b in ('stable', 'beta') if (key := f'{root}.{b}') in literals), [])
    protected = set(own) if fork_rules else set()
    for chain, module in data['module_mappings'].items():
        name = module['name'] or f'_{chain}'
        current = fork_rules and root in module['ids']
        for prop, history in module['classname_mappings'].items():
            key = closest(history, root, same)
            target = history[key if key is not None else next(reversed(history))]
            for value in history.values():
                if value != target:
                    aliases[value] = target
            aliases[f'{name}_{prop}'] = target
            aliases[f'_{chain}_{prop}'] = target
            if current and is_class(target):
                protected.add(target)

    for value in protected:
        aliases.pop(value, None)
    return aliases


def dump_values(repo, modules, version, branch):
    dump = load(repo / 'webpack' / f'{version}.{branch}.json')
    for chain, module in modules.items():
        module_id = module['ids'].get(version)
        if module_id is None:
            continue
        values = dump[module_id]
        # The source generator selects the properties to map from the module's first dump.
        for prop, history in module['classname_mappings'].items():
            value = values.get(prop)
            if isinstance(value, str):
                yield (chain, prop), history, value


def continue_moves(modules, versions, current):
    additions = []
    for branch, present in current.items():
        same = branch_versions(versions, branch)
        latest = max(same, key=int)
        by_name = {}
        for (chain, prop), value in present.items():
            history = modules[chain]['classname_mappings'][prop]
            by_name.setdefault(prop, []).append((value, history))

        for chain, module in modules.items():
            for prop, history in module['classname_mappings'].items():
                if not history or (chain, prop) in present:
                    continue
                last = closest(history, latest, same) or max(history, key=int)
                value = history[last]
                moved = [other for target, other in by_name.get(prop, ())
                         if target != value and value in other.values()]
                if len(moved) == 1:
                    for key, target in moved[0].items():
                        if int(key) > int(last) and (key in same or key not in versions):
                            additions.append((history, key, target))

    # Both branches must choose their destination from the original histories.
    for history, key, value in additions:
        history[key] = value


def build_mappings(repo: Path) -> dict:
    versions = {}
    labels = (path.stem.split('.') for path in (repo / 'webpack').glob('*.json'))
    for version, branch in sorted(labels, key=lambda pair: (int(pair[0]), BRANCHES.index(pair[1]))):
        versions.setdefault(version, []).append(branch)

    modules = load(repo / 'classname_mappings.json')['module_mappings']
    for module in modules.values():
        for prop, source in module['classname_mappings'].items():
            # Keep beta.orig.json seeds and any history predating the retained dumps.
            module['classname_mappings'][prop] = {
                key: value for key, value in source.items()
                if isinstance(value, str) and (key not in versions or key not in module['ids'])
            }

    literals = {path.stem: load(path) for path in sorted((repo / 'webpack-literals').glob('*.json'))}
    # A seed name that every retained build's CSS uses as written is Steam's plain class, not an old name;
    # translating it would move a theme's rule off it. Apply only when every retained build has a list.
    if literals and all(f'{version}.{branch}' in literals for version, branches in versions.items()
                        for branch in branches):
        always = set.intersection(*(set(names) for names in literals.values()))
        for module in modules.values():
            for history in module['classname_mappings'].values():
                for key in [key for key, value in history.items() if key not in versions and value in always]:
                    del history[key]

    previous = {branch: {} for branch in BRANCHES}
    current = {}
    latest = {branch: max(branch_versions(versions, branch), key=int, default=None) for branch in BRANCHES}
    for version, branches in versions.items():
        shared = {}
        for branch in branches:
            last = previous[branch]
            present = None
            if version == latest[branch]:
                present = current[branch] = {}
            for key, history, value in dump_values(repo, modules, version, branch):
                if len(branches) > 1 and shared.setdefault(key, value) != value:
                    raise ValueError(f'Branches disagree at {version} {key}: {shared[key]!r} vs {value!r}')
                if last.get(key) != value:
                    history[version] = last[key] = value
                if present is not None:
                    present[key] = value

    continue_moves(modules, versions, current)
    for module in modules.values():
        module['classname_mappings'] = {
            prop: dict(sorted(history.items(), key=lambda item: int(item[0])))
            for prop, history in module['classname_mappings'].items() if history
        }

    return {
        'generated': datetime.now(UTC).isoformat(),
        'versions': versions,
        'module_mappings': modules,
        'literals': literals,
    }


def check_structure(data):
    missing = {'generated', 'versions', 'module_mappings', 'literals'} - data.keys()
    if missing:
        raise ValueError(f'Missing mapping fields: {sorted(missing)}')
    if not data['versions']:
        raise ValueError('No retained versions')
    for version, branches in data['versions'].items():
        if not isinstance(branches, list) or not branches or not set(branches) <= set(BRANCHES):
            raise ValueError(f'Invalid branches for {version}: {branches!r}')
    for chain, module in data['module_mappings'].items():
        missing = {'name', 'ids', 'classname_mappings', 'ignore_webpack_keys'} - module.keys()
        if missing:
            raise ValueError(f'Missing fields for {chain}: {sorted(missing)}')


def check_history(data, repo: Path):
    for branch in BRANCHES:
        same = branch_versions(data['versions'], branch)
        for version in sorted(same, key=int):
            for key, history, expected in dump_values(repo, data['module_mappings'], version, branch):
                match = closest(history, version, same)
                actual = history.get(match)
                if actual != expected:
                    raise ValueError(f'{version}.{branch} {key}: expected {expected!r}, got {actual!r}')


def check_equivalence(data, repo: Path):
    errors = []
    for branch in BRANCHES:
        same = branch_versions(data['versions'], branch)
        if not same:
            continue
        latest = max(same, key=int)
        lists = load(repo / f'{branch}.json')
        old = {alias: items[-1] for items in lists.values() for alias in items[:-1]}
        new = resolve(data, latest, branch, fork_rules=True)
        if old == new:
            continue
        dump = load(repo / 'webpack' / f'{latest}.{branch}.json')
        current = {value for module in dump.values() for value in module.values() if is_class(value)}
        differences = (
            ('missing in 2.2', old.keys() - new.keys()),
            ('extra in 2.2', new.keys() - old.keys()),
            ('different target', {key for key in old if key in new and old[key] != new[key]}),
        )
        # Removed classes can end properties differently, but never rewrite a class the build still exports.
        ignored = {key for _, keys in differences for key in keys
                   if key not in current and old.get(key) not in current and new.get(key) not in current}
        if ignored:
            print(f'{latest}.{branch}: ignored: {len(ignored)} differences between removed classes')
            for key in sorted(ignored)[:5]:
                print(f'  {key!r}: 2.1={old.get(key)!r}, 2.2={new.get(key)!r}')
            for _, keys in differences:
                keys.difference_update(ignored)
            if not any(keys for _, keys in differences):
                continue
        errors.append(f'{latest}.{branch}: {len(old)} aliases in 2.1, {len(new)} in 2.2')
        for category, keys in differences:
            errors.append(f'{category}: {len(keys)}')
            for key in sorted(keys)[:20]:
                errors.append(f'  {key!r}: 2.1={old.get(key)!r}, 2.2={new.get(key)!r}')
    if errors:
        raise ValueError('\n'.join(errors))


def emit(repo: Path):
    data = build_mappings(repo)
    check_structure(data)
    check_history(data, repo)
    check_equivalence(data, repo)
    with (repo / 'mappings.json').open('w', encoding='utf-8') as fp:
        json.dump(data, fp, separators=(',', ':'))


if __name__ == '__main__':
    try:
        emit(Path('.'))
    except ValueError as error:
        raise SystemExit(str(error))
