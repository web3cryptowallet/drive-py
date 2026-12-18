"""Filesystem navigation and duplicate inspection."""

# IMPORT FILESYSTEM NAVIGATION AND DUPLICATE INSPECTION DEPENDENCIES [

import os

from .adapter.memory import MemoryDBAdapter
from .nodes import VFSNode
from .paths import is_image_path, aliases, get_real_path, get_stat_info, path_update_prefix, catalog_identity_path
from .adapter.redis import RedisDBAdapter
from .adapter.sqlite import SQLiteDBAdapter
from .adapter.fragmented import FragmentedSQLiteDBAdapter
from .utils import normalize_path

# IMPORT FILESYSTEM NAVIGATION AND DUPLICATE INSPECTION DEPENDENCIES ]
# NAVIGATE FILES AND INSPECT DUPLICATES [

class VirtualFS:
    # SELECT AND INITIALIZE FILESYSTEM STORAGE [

    def __init__(self, data, db_type="memory", rebuild_db=False, **db_kwargs):
        
        # Instantiate adapter dynamically based on db_type
        if db_type == "memory":
            self.db = MemoryDBAdapter(**db_kwargs)
        elif db_type == "sqlite":
            self.db = (FragmentedSQLiteDBAdapter(**db_kwargs)
                       if db_kwargs.get('fragments') or db_kwargs.get('refragment')
                       or self._has_fragments(db_kwargs.get('db_path', 'drivevfs'))
                       else SQLiteDBAdapter(**db_kwargs))
        elif db_type == "redis":
            self.db = RedisDBAdapter(**db_kwargs)
        else:
            raise ValueError(f"Unknown db_type: {db_type}")

        if db_type == "memory" or rebuild_db:
            self.db.build(data["files"], data.get("hashes", {}))

        self.images = {}
        self.image_paths = {}
        self._local_nodes = {}
        self.cwd = self.db.get_root()
        self.load_image_paths()

    @staticmethod
    def _has_fragments(filename):
        import sqlite3
        if not os.path.isfile(filename):
            return False
        conn = sqlite3.connect(filename)
        try:
            return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE name='db_fragments'").fetchone())
        finally:
            conn.close()

    # SELECT AND INITIALIZE FILESYSTEM STORAGE ]
    # MERGE LOG DATA AND REFRESH CURRENT DIRECTORY [

    def update(self, data):
        """Merge a log into SQLite and refresh the current directory metadata."""
        if not isinstance(self.db, SQLiteDBAdapter):
            raise NotImplementedError("Incremental updates require SQLite")
        current_path = self.cwd.id if self.cwd else ''
        self.db.update(data['files'], data.get('hashes'))
        self.cwd = self.get_from_path(current_path) if current_path else self.db.get_root()

    # MERGE LOG DATA AND REFRESH CURRENT DIRECTORY ]
    # NAVIGATE AND LIST THE CURRENT DIRECTORY [

    def pwd(self):
        return self.cwd.id or "/"

    def start_in_current_directory(self, path=None):
        """Open a local startup path (default: cwd), translating drive aliases."""
        explicit = path is not None
        path = os.path.abspath(os.path.expanduser(os.fspath(path))) if explicit else os.getcwd()
        if explicit and not os.path.isdir(path):
            raise ValueError(f'Startup path is not a directory: {path}')
        # Match physical targets so symlinked startup paths and mount roots
        # reuse the catalog alias instead of opening an unindexed local tree.
        path = os.path.realpath(path)
        mounts = [(alias, os.path.realpath(os.path.expanduser(local)))
                  for alias, local in aliases.items()]
        for alias, local in sorted(mounts, key=lambda item: len(item[1]), reverse=True):
            if path == local or path.startswith(local.rstrip('/') + '/'):
                path = '/' + alias + path[len(local):]
                break
        # Prefer an imported startup-relative catalog when opening launch cwd.
        startup = os.path.realpath(os.getcwd())
        relative_root = self.db.get_child(self.db.get_root(), '~:')
        if relative_root is not None and (path == startup or path.startswith(startup.rstrip('/') + '/')):
            path = '/~:' + ('/' + os.path.relpath(path, startup) if path != startup else '')
        node = self.get_from_path(path)
        if node and node.is_dir:
            self.cwd = node
        elif explicit:
            raise ValueError(f'Cannot open startup directory: {path}')

    def load_image_paths(self):
        if not isinstance(self.db, SQLiteDBAdapter):
            return
        db = self.db
        self.image_paths = {alias: (source, root) for alias, source, root in db.conn.execute(
            'SELECT alias, source, root FROM image_file_paths')}
        legacy = dict(db.conn.execute('SELECT alias, directory FROM image_paths'))
        if not legacy:
            return
        roots = {node.id for node in db.get_children(db.get_root()) if is_image_path(node.id)}
        if db.conn.execute("SELECT 1 FROM sqlite_master WHERE name='scan_state'").fetchone():
            roots.update(row[0] for row in db.conn.execute(
                "SELECT key FROM scan_state WHERE kind='image_details'"))
        for root in sorted(roots):
            alias, _, filename = root.lstrip('/').partition(':')
            if alias in legacy and filename and '/' not in filename:
                self.register_image_path(os.path.join(legacy[alias], filename), root)

    def register_image_path(self, source, legacy_root=None):
        for alias, (known, root) in self.image_paths.items():
            if known == source:
                return alias, root
        kind = os.path.splitext(source)[1].lower().lstrip('.')
        if isinstance(self.db, SQLiteDBAdapter):
            alias, root = self.db.image_file_path(kind, source, legacy_root)
        else:
            index = 0
            while f'~fs-{kind}{index}' in self.image_paths:
                index += 1
            alias = f'~fs-{kind}{index}'
            root = f'/{alias}:{os.path.basename(source)}'
        self.image_paths[alias] = (source, root)
        return alias, root

    def assign_image_alias(self, image):
        _, root = self.register_image_path(str(image.source))
        image.use_catalog_root(root)

    def image_path_mappings(self):
        return {alias: source for alias, (source, _) in self.image_paths.items()}

    def image_catalog_roots(self, source):
        return [root for known, root in self.image_paths.values() if known == source]

    def catalog_image(self, path):
        return next((source for source, root in self.image_paths.values() if root == path), None)

    def display_image_path(self, path):
        root, _, relative = path.lstrip('/').partition('/')
        for alias, (source, catalog_root) in self.image_paths.items():
            if catalog_root == '/' + root:
                return f'{alias}:{os.path.basename(source)}' + ('/' + relative if relative else '')
        return path.lstrip('/')

    def resolve_image_path(self, path):
        root, _, relative = path.lstrip('/').partition('/')
        alias, _, filename = root.partition(':')
        mapping = self.image_paths.get(alias)
        if mapping and (not filename or filename == os.path.basename(mapping[0])):
            return mapping[1] + ('/' + relative if relative else '')
        return '/' + path.lstrip('/')

    def image_for(self, path):
        if not path or not is_image_path(path):
            return None
        return next((im for root, im in self.images.items()
                     if path == root or path.startswith(root + '/')), None)

    def _parent(self, node):
        if node.id in self.images:
            return self.images[node.id].parent
        source = self.catalog_image(node.id) if is_image_path(node.id) else None
        if source:
            return self.get_from_path(os.path.dirname(source))
        if node.parent_id is None:
            return None
        route = node.info.get('_navigation_path')
        if route and route != '/:':
            return self.get_from_path(route.rsplit('/', 1)[0] or '/')
        return self.get_from_path(node.parent_id)

    def _home_identity(self, path):
        """Unify home namespace, mapped home aliases and explicit disk paths."""
        if path.startswith(('/~:', '~:')):
            return path
        local = os.path.normpath(get_real_path(path))
        home = os.path.normpath(os.path.expanduser('~'))
        if local != home and not local.startswith(home.rstrip('/') + '/'):
            return path
        roots = [(key, os.path.normpath(os.path.expanduser(value)))
                 for key, value in aliases.items() if value != '0']
        key = next((key for key, root in roots if root == home), '~0:')
        return os.path.normpath('/' + key + local[len(home):])

    @staticmethod
    def _with_navigation_path(node, path):
        from copy import copy
        node = copy(node)
        node.info = dict(node.info)
        node.info['_navigation_path'] = path
        return node

    def _child(self, parent, name, *, catalog_lookup=None, catalog_root=None, stat_info=None):
        if is_image_path(parent.id):
            return self.get_from_path(parent.id + "/" + name)
        node = self._lookup_child(parent, name, catalog_lookup=catalog_lookup,
                                  catalog_root=catalog_root, stat_info=stat_info)
        route = parent.info.get('_navigation_path')
        if node is not None and parent.id == '' and name in aliases:
            node = self._with_navigation_path(node, '/' + name)
        elif node is not None and route:
            node = self._with_navigation_path(node, route.rstrip('/') + '/' + name)
        return node

    def _catalog_paths(self, path, local):
        candidates = [local, '/:' + local, self._home_identity(path)]
        for alias, root in sorted(aliases.items(), key=lambda item: len(item[1]), reverse=True):
            if root == '0':
                continue
            root = os.path.abspath(os.path.expanduser(root)).rstrip('/') or '/'
            if local == root or local.startswith(root.rstrip('/') + '/'):
                candidates.append('/' + alias + '/' + local[len(root):].lstrip('/'))
        return candidates

    def _catalog_for_local_path(self, path, *, catalog_lookup=None, catalog_root=None):
        """Reuse a catalog node by lexical disk path, without resolving symlinks."""
        if path.startswith(('/~:', '/@:')):
            return None
        local = os.path.normpath(get_real_path(path))
        if local == '/':
            return None
        candidates = self._catalog_paths(path, local)
        lookup = catalog_lookup or self.db.get_child
        for candidate in candidates:
            _, parts = normalize_path(candidate)
            node = catalog_root if catalog_root is not None else self.db.get_root()
            for part in parts:
                node = lookup(node, part)
                if node is None:
                    break
            if node is not None and os.path.normpath(get_real_path(node.id)) == local:
                from copy import copy
                node = copy(node)
                node.name = path.rsplit('/', 1)[-1]
                node.info = dict(node.info)
                return node
        return None

    def _lookup_child(self, parent, name, *, catalog_lookup=None, catalog_root=None, stat_info=None):
        if parent.id == '' and name in ('/', ':') and os.name == 'posix':
            return VFSNode('/:', '/', True, parent_id='', info={'path': ':/', 'status': 'new', '_navigation_path': '/:'})
        node = (catalog_lookup or self.db.get_child)(parent, name)
        if node is not None:
            return node
        path = parent.id + '/' + name
        if parent.id == '' and name in aliases and aliases[name] != '0':
            # Configured drives are navigation roots even before their first scan
            # and while detached. Do not insert these placeholders into storage.
            return self._local_node(path, '') or VFSNode(
                path, name, True, parent_id='',
                info={'path': path, 'hashinfo': None, 'status': 'new'})
        catalog = self._catalog_for_local_path(path, catalog_lookup=catalog_lookup,
                                                catalog_root=catalog_root)
        if catalog is not None:
            return catalog
        canonical = self._home_identity(path)
        if canonical != path:
            # Catalog candidates were already checked without filesystem fallback.
            # Never restart tree traversal here: an intermediate alias component
            # can canonicalize back to the very path being traversed.
            if os.path.normpath(get_real_path(canonical)) != os.path.normpath(get_real_path(path)):
                canonical = path
            node = self._local_node(canonical, canonical.rpartition('/')[0], stat_info=stat_info)
            if node is not None:
                from copy import copy
                node = copy(node)
                node.name = name
                return node
        return self._local_node(path, parent.id, stat_info=stat_info)

    def _local_node(self, path, parent_id, *, stat_info=None):
        info = get_stat_info(path) if stat_info is None else stat_info
        if not info.get('exists') and not info.get('is_symlink'):
            return None
        size = info.get('size', 0)
        if not info.get('exists') and info.get('is_symlink'):
            try:
                size = os.lstat(get_real_path(path)).st_size
            except OSError:
                return None
        node = VFSNode(path, path.rsplit('/', 1)[-1], info.get('is_dir', False),
                       size=size, parent_id=parent_id,
                       info={'path': path, 'hashinfo': None, 'status': 'new'})
        if parent_id == "":
            self._local_nodes[path] = node
        return node

    def list_nodes(self, node=None, *, infos=None):
        """Merge immediate disk entries with database nodes without changing storage."""
        node = node or self.cwd
        children = {child.name: child for child in self.db.get_children(node)}
        image = self.image_for(node.id)
        if image:
            result = []
            for name in image.list(node.id):
                path = node.id + '/' + name
                result.append(image.node(path, children.get(name)))
                if infos is not None:
                    infos[path] = image.info(path)
            return sorted(result, key=lambda item: (not item.is_dir, item.name))
        if is_image_path(node.id):
            return sorted(children.values(), key=lambda child: (not child.is_dir, child.name))
        # Bound catalog work by directories/namespaces, not by disk entry count.
        catalog_children = {node.id: children.copy()}
        catalog_root = self.db.get_root()

        def directory_children(parent):
            if parent.id not in catalog_children:
                catalog_children[parent.id] = {child.name: child for child in self.db.get_children(parent)}
            return catalog_children[parent.id]

        def lookup(parent, name):
            return directory_children(parent).get(name)

        # Resolve equivalent catalog directories once, then merge their children.
        real = os.path.normpath(get_real_path(node.id)) if node.id else None
        equivalent = {}
        if node.id and not node.id.startswith(('/~:', '/@:')):
            for candidate in self._catalog_paths(node.id, real):
                parent = catalog_root
                for part in normalize_path(candidate)[1]:
                    parent = lookup(parent, part)
                    if parent is None:
                        break
                if parent is not None and (parent.id == '' and real == '/' or
                        os.path.normpath(get_real_path(parent.id)) == real):
                    for name, child in directory_children(parent).items():
                        # Catalog aliases at the virtual root may refer elsewhere.
                        if parent.id == '' and os.path.normpath(get_real_path(child.id)) != os.path.join(real, name):
                            continue
                        equivalent.setdefault(name, child)
        for name, child in equivalent.items():
            children.setdefault(name, child)
        canonical_parent = self._home_identity(node.id) if node.id else ''
        # A child that is itself a mount/home root needs full path equivalence.
        boundary_names = set()
        if node.id:
            for target in [os.path.expanduser('~'), *aliases.values()]:
                if target == '0':
                    continue
                target = os.path.normpath(os.path.abspath(os.path.expanduser(target)))
                if os.path.dirname(target) == real:
                    boundary_names.add(os.path.basename(target))
        stats = {}
        # The empty root is a virtual collection of drives, not the host root.
        if node.id:
            try:
                with os.scandir(get_real_path(node.id)) as entries:
                    for entry in entries:
                        info = get_stat_info(entry.path, entry=entry)
                        if entry.name not in children:
                            if entry.name in boundary_names:
                                child = self._child(node, entry.name, catalog_lookup=lookup,
                                                    catalog_root=catalog_root, stat_info=info)
                            elif entry.name in equivalent:
                                from copy import copy
                                child = copy(equivalent[entry.name])
                                child.info = dict(child.info)
                            else:
                                child = self._local_node(canonical_parent + '/' + entry.name,
                                                         canonical_parent, stat_info=info)
                            if child:
                                children[entry.name] = child
                        stats[entry.name] = info
            except OSError:
                pass
        else:
            for alias, local in aliases.items():
                if local != '0' and alias not in children:
                    children[alias] = self._child(node, alias, catalog_lookup=lookup,
                                                  catalog_root=catalog_root)
            for child in self._local_nodes.values():
                if (child.parent_id == '' and child.name not in children
                        and child.name in (*aliases, '~:', '~0:')):
                    children[child.name] = child
        if real:
            for source, root in self.image_paths.values():
                filename = os.path.basename(source)
                if os.path.dirname(source) == real and filename not in stats:
                    cached = self.db.get_child(catalog_root, root.lstrip('/'))
                    if cached:
                        children[filename] = VFSNode(
                            canonical_parent + '/' + filename, filename, False, parent_id=node.id,
                            info={'offline_image': cached.id, 'status': 'tracked'})
        if not node.id and os.name == 'posix':
            # A navigation entry, never a catalog insertion. Explicit : bypasses aliases.
            children.pop(':', None)
            children['/'] = self._child(node, '/')
        if not node.id:
            children = {name: self._with_navigation_path(child, '/' + name) if name in aliases else child
                        for name, child in children.items()}
        route = node.info.get('_navigation_path')
        if route:
            children = {name: self._with_navigation_path(child, route.rstrip('/') + '/' + name)
                        for name, child in children.items()}
        for child in children.values():
            info = stats.get(child.name)
            if info is None:
                info = get_stat_info(child.id)
            if infos is not None:
                infos[child.id] = info
            if child.info.get('status') != 'new':
                child.info['status'] = 'tracked' if info.get('exists') else 'deleted'
        return sorted(children.values(), key=lambda child: (child.id != '/:', not child.is_dir, child.name))

    def listdir(self, node = None):
        if node is None:
            node = self.cwd

        result = [("..", True)] if self._parent(node) else []
        result.extend((child.name, child.is_dir) for child in self.list_nodes(node))
        return result

    def enter(self, name):
        if name == "..":
            parent = self._parent(self.cwd)
            if parent:
                self.cwd = parent
            return

        node = self._child(self.cwd, name)
        if node and node.is_dir:
            self.cwd = node

    def get_cwd(self) -> VFSNode:
        return self.cwd

    def get(self, name) -> VFSNode:
        if name == "..":
            return self._parent(self.cwd)
        return self._child(self.cwd, name)

    # NAVIGATE AND LIST THE CURRENT DIRECTORY ]
    # INSPECT FILE METADATA AND DUPLICATE CONTENT [

    def get_full_info(self, node, only_stat=False):
        current_path = node.id
        image = self.image_for(current_path)
        info = image.info(current_path) if image else get_stat_info(current_path)
        if node.is_dir or only_stat:
            return info

        # ADD DUPS

        file_hash = node.info.get('hashinfo')
        
        # Fetch duplicates from the database instead of memory
        all_dups = self.get_hash_dups(file_hash)
        
        dups = [p for p in map(self.decode_source_path, all_dups) if p != current_path]
        
        dups_states = [get_stat_info(dup) for dup in dups]


        order = sorted(range(len(dups)), key=lambda i: dups[i].lower())
        dups = [dups[i] for i in order]
        dups_states = [dups_states[i] for i in order]

        info["dups"] = dups
        info["dups_states"] = dups_states

        return info

    def get_hash_dups(self, file_hash):
        """Returns a set of paths that share the same hash."""
        return self.db.get_hash_dups(file_hash) if file_hash else []

    def get_hash_counts(self, hashes):
        hashes = set(digest for digest in hashes if digest)
        if isinstance(self.db, SQLiteDBAdapter):
            return self.db.get_hash_counts(hashes)
        return {digest: len(self.get_hash_dups(digest)) for digest in hashes}

    # INSPECT FILE METADATA AND DUPLICATE CONTENT ]
    # LOOK UP A NODE BY VIRTUAL PATH [

    def decode_source_path(self, path):
        root = self.db.get_root()
        startup = self.db.get_child(root, '~:') if root is not None else None
        first = path.split('/', 1)[0]
        legacy = self.db.get_child(root, first) if root is not None and first else None
        if startup is not None or (not path.startswith('/') and legacy is None):
            path = catalog_identity_path(path)
        return '/' + normalize_path(path_update_prefix(path))[0]

    def get_from_path(self, fullpath):
        if not fullpath or fullpath == "/":
            return self.db.get_root()
        if is_image_path(fullpath):
            fullpath = self.resolve_image_path(fullpath)
        image = self.image_for(fullpath)
        if image:
            try:
                return image.node(fullpath)
            except OSError:
                return None
        if is_image_path(fullpath):
            node = self.db.get_root()
            for name in normalize_path(fullpath)[1]:
                node = self.db.get_child(node, name)
                if node is None:
                    break
            return node
        original = fullpath
        if not fullpath.startswith('/'):
            fullpath = self.decode_source_path(fullpath)
        if fullpath.lstrip('/').split('/', 1)[0] not in aliases:
            fullpath = self._home_identity(fullpath)
        path, parts = normalize_path(fullpath)
        node = self.db.get_root()
        for p in parts:
            node = self._child(node, p)
            if node is None:
                break
        first = original.lstrip('/').split('/', 1)[0]
        if node is not None and (original.startswith(('/:', ':/')) or
                                 (original.startswith('/') and first not in aliases
                                  and first not in ('~:', '~0:', '@:'))):
            local = os.path.normpath(get_real_path(original))
            node = self._with_navigation_path(node, '/:' + (local if local != '/' else ''))
        return node

    # LOOK UP A NODE BY VIRTUAL PATH ]

# NAVIGATE FILES AND INSPECT DUPLICATES ]
