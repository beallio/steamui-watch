import os, json, hashlib, base64

from lib.mapping_diff import MappingDiff
from lib.version import Version
from lib.webpack import WebpackModuleMatch

base_path = "./webpack"
base_module_path = "./webpack-mappings"
#modules = [ModuleMapping(x, raw_modules[x]) for x in raw_modules]
files = [Version(f) for f in os.listdir(base_path) if os.path.isfile(os.path.join(base_path, f))]
files.sort(key=lambda x: x.timestamp)
beta = [x for x in files if x.type.lower() == "beta"]
stable = [x for x in files if x.type.lower() == "stable"]

print(beta)
print(stable)

class MappingEntry:
    def from_file(self, raw : dict):
        self.raw = raw
        self.dst = raw["new"]
        self.possible_mappings = raw["possible_mappings"]

        return self

    def from_generation(self, module_match : WebpackModuleMatch):
        self.dst = module_match.search.id
        self.possible_mappings = {}

        for x in module_match.matches:
            self.possible_mappings[x.module.id] = x.match_percentage

        return self

    def to_dict(self) -> dict:
        return {
            "new": self.dst,
            "possible_mappings": self.possible_mappings
        }

class Mapping:
    def __init__(self, base : Version, new : Version):
        self.is_beta = new.type.lower() == "beta" 
        self.base_version = base
        self.new_version = new
        self.base_ids = base.load().ids # TODO: Pull this from somewhere else
        self.new_ids = new.load().ids # TODO: Pull this from somewhere else

    def from_file(self, filename : str):
        with open(filename, 'r') as fp:
            self.raw = json.load(fp)
        
        self.new : list[MappingEntry] = [MappingEntry().from_file(x) for x in self.raw["new"]]
        self.mapped : dict[str, MappingEntry] = {}

        for x in self.raw["mapped"]:
            self.mapped[x] = MappingEntry().from_file(self.raw["mapped"][x])

    def from_generation(self, output : tuple[dict[str, WebpackModuleMatch], list[WebpackModuleMatch]]):
        self.new : list[MappingEntry] = [MappingEntry().from_generation(x) for x in output[1]]
        self.mapped : dict[str, MappingEntry] = {}

        for x in output[0]:
            self.mapped[x] = MappingEntry().from_generation(output[0][x])

    def to_file(self, filename : str):
        self.raw = {"new": [x.to_dict() for x in self.new], "mapped": {} }
        for x in self.mapped:
            self.raw["mapped"][x] = self.mapped[x].to_dict()
        
        with open(filename, 'w') as fp:
            json.dump(self.raw, fp)
        
    def map(self, base_id : str) -> str|None:
        if base_id in self.mapped:
            return self.mapped[base_id].dst
        
        if base_id not in self.new_ids:
            return None

        return base_id
    
    def __str__(self) -> str:
        return f"{str(self.base_version)}->{str(self.new_version)}"
    
    def __repr__(self) -> str:
        return str(self)

def generate(base : Version, new : Version) -> Mapping:
    filename = os.path.join(base_module_path, f"{base.timestamp}to{new.timestamp}.json")
    mapping = Mapping(base, new)

    if os.path.exists(filename):
        print(f"{filename} exists already, loading...")
        mapping.from_file(filename)
        return mapping
    
    mappingDiff = MappingDiff(base, new)
    diff = mappingDiff.process()
    mapping.from_generation(diff)
    mapping.to_file(filename)
    return mapping

def get_module_id(version: str, module_id: str, is_beta : bool) -> str:
    m = hashlib.sha256()
    m.update(f"{version}:{module_id}:{'b' if is_beta else 's'}".encode('utf-8'))
    
    return base64.urlsafe_b64encode(m.digest()).decode('utf-8').replace("-", "z").replace("_", "Z")[:8]
    
TRACKER = {}

class Chain:
    def __init__(self, starting_version : str, starting_module_id : str, is_starting_beta : bool):
        self.id = get_module_id(starting_version, starting_module_id, is_starting_beta)
        self.chain = {}
        self.add(starting_version, starting_module_id, is_starting_beta)
    
    def add(self, version : str, module_id : str, is_beta : bool):
        if version in self.chain and self.chain[version] != module_id:
            raise Exception(f"Chain {self.id} already contains a different module for version {version}")
        self.chain[version] = module_id

        id = get_module_id(version, module_id, is_beta)
        if id in TRACKER:
            print(self.chain)
            print(TRACKER[id].chain)
            print(TRACKER[id] == self)
            raise Exception(f"Chain with id {id} already exists!")
        
        TRACKER[id] = self

if __name__ == "__main__":
    all : dict[str, list[str]] = {}
    first_stable = stable[0]
    first_beta = beta[0]
    first_stable_data = first_stable.load()

    stable_version_chain = [generate(stable[idx], stable[idx + 1]) for idx, x in enumerate(stable[:-1])]
    beta_version_chain = [generate(first_stable, first_beta)] + [generate(beta[idx], beta[idx + 1]) for idx, x in enumerate(beta[:-1])]
    all_version_chain = stable_version_chain + beta_version_chain
    all_version_chain.sort(key=lambda x: x.new_version.timestamp, reverse=False)
    chains : list[Chain] = []

    last_beta = last_stable = first_stable.timestamp

    for x in first_stable_data.ids.keys():
        chains.append(Chain(first_stable.timestamp, first_stable_data.ids[x].id, False))

    loaded = {}

    def module_content(version : str, module_id : str) -> dict|None:
        for x in files:
            if x.timestamp == version:
                if str(x) not in loaded:
                    loaded[str(x)] = x.load().raw
                if module_id in loaded[str(x)]:
                    return loaded[str(x)][module_id]
        return None

    def is_class(value) -> bool:
        # Same values classname_mappings.py skips: breakpoints such as 800px and localization strings.
        return isinstance(value, str) and len(value) > 0 and not value[0].isnumeric() and " " not in value

    def returning_chain(version : str, module_id : str, claimed : set) -> Chain|None:
        """The history of a module that was missing from the builds since its last point and is back
        with the same ID and the same classes. Old runtime dumps left out modules the client had not loaded."""
        content = module_content(version, module_id)
        best = None
        for chain in chains:
            last = max(chain.chain, key=int)
            if chain in claimed or chain.chain[last] != module_id or int(last) >= int(version):
                continue
            old = module_content(last, module_id) or {}
            shared = old.keys() & content.keys()
            if not any(is_class(old[k]) for k in shared) or any(old[k] != content[k] for k in shared):
                continue
            if best is None or int(last) > int(max(best.chain, key=int)):
                best = chain
        return best

    for mapping in all_version_chain:
        success = 0
        fail = 0
        base_is_beta = mapping.base_version.type.lower() == "beta"
        source_chains = {
            module_id: TRACKER.get(get_module_id(mapping.base_version.timestamp, module_id, base_is_beta))
            for module_id in mapping.base_ids
        }
        claimed_chains = {chain for module_id, chain in source_chains.items()
                          if chain is not None and mapping.map(module_id) is not None}

        for new_module in mapping.new:
            existing_stable_chain_id = get_module_id(last_stable, new_module.dst, False)
            existing_beta_chain_id = get_module_id(last_beta, new_module.dst, True)
            # A new module cannot take a chain already continuing in this version.

            if existing_beta_chain_id in TRACKER and TRACKER[existing_beta_chain_id] not in claimed_chains:
                chain : Chain = TRACKER[existing_beta_chain_id]
                chain.add(mapping.new_version.timestamp, new_module.dst, mapping.is_beta)
            elif existing_stable_chain_id in TRACKER and TRACKER[existing_stable_chain_id] not in claimed_chains:
                chain : Chain = TRACKER[existing_stable_chain_id]
                chain.add(mapping.new_version.timestamp, new_module.dst, mapping.is_beta)
            elif (chain := returning_chain(mapping.new_version.timestamp, new_module.dst, claimed_chains)) is not None:
                chain.add(mapping.new_version.timestamp, new_module.dst, mapping.is_beta)
            else:
                chain = Chain(mapping.new_version.timestamp, new_module.dst, mapping.is_beta)
                chains.append(chain)
            claimed_chains.add(chain)
                
            success += 1

        for old_module_id in mapping.base_ids:
            new_module_id = mapping.map(old_module_id)

            if new_module_id is None:
                print(f"Module {old_module_id} from {mapping.base_version.timestamp} does not exist in {mapping.new_version.timestamp}")
                fail += 1
                continue

            chain = source_chains[old_module_id]
            if chain is None:
                fail += 1
                print(f"Chain from {mapping.base_version}:{old_module_id} to {mapping.new_version}:{new_module_id} does not exist!")
                continue

            success += 1
            chain.add(mapping.new_version.timestamp, new_module_id, mapping.is_beta)
        
        if mapping.is_beta:
            last_beta = mapping.new_version.timestamp
        else:
            last_stable = mapping.new_version.timestamp

        print(f"Successfully mapped {success} modules, failed to map {fail} modules in mapping {mapping.base_version.timestamp}->{mapping.new_version.timestamp}.")

    # A stable and a beta history can reach the same module in a client version both branches
    # share. One module/version point may only have one history, so join those chains, keeping
    # the first-created chain id.
    root = {chain.id: chain.id for chain in chains}
    order = {chain.id: index for index, chain in enumerate(chains)}
    point_owner = {}

    def find(chain_id : str) -> str:
        while root[chain_id] != chain_id:
            root[chain_id] = root[root[chain_id]]
            chain_id = root[chain_id]

        return chain_id

    for chain in chains:
        for version, module_id in chain.chain.items():
            point = (version, module_id)

            if point in point_owner:
                older, newer = find(point_owner[point]), find(chain.id)
                if older != newer:
                    if order[newer] < order[older]:
                        older, newer = newer, older
                    root[newer] = older
            else:
                point_owner[point] = chain.id

    for chain in chains:
        owner = find(chain.id)

        if owner not in all:
            all[owner] = {}

        for version, module_id in chain.chain.items():
            if version in all[owner] and all[owner][version] != module_id:
                raise Exception(f"Chain {owner} already contains a different module for version {version}")

            all[owner][version] = module_id

    with open("./webpack_id_mappings.json", 'w') as fp:
        json.dump(all, fp)