"""Read directories and file ranges in a dedicated Dissect interpreter."""
from contextlib import ExitStack
import json
import logging
import re
from importlib.metadata import version as package_version
from pathlib import Path
import runpy
import stat
import sys
import tempfile


def progress(message):
    print(json.dumps({"progress": message}), flush=True)


def send_bytes(data):
    output = sys.stdout.buffer
    output.write((json.dumps({'binary': len(data)}) + '\n').encode())
    output.write(data)
    output.flush()


def partition_bounds(vol):
    disk = getattr(vol.vs, '_disk', None)
    sector_size = getattr(disk, 'sector_size', None)
    entry = getattr(vol.raw, 'raw', None)
    if sector_size and hasattr(entry, 'first_lba') and hasattr(entry, 'last_lba'):
        # GPT records the final LBA inclusively.
        return entry.first_lba * sector_size, (entry.last_lba - entry.first_lba + 1) * sector_size, sector_size
    return vol.offset, vol.size, sector_size


def partition_geometry(vol):
    offset, size, sector_size = partition_bounds(vol)
    lines = [f"Offset: {offset:,} bytes", f"Size: {size:,} bytes"]
    if sector_size and size:
        start = offset // sector_size
        end = (offset + size - 1) // sector_size
        lines.extend([f"Start sector: {start:,}", f"End sector: {end:,}",
                      f"Sectors: {end - start + 1:,} × {sector_size} bytes"])
    if vol.type is not None:
        lines.append(f"Partition type: {vol.type}")
    if vol.guid:
        lines.append(f"Partition GUID: {vol.guid}")
    return lines


def volume_kind(vol, helper):
    if vol.fs is not None:
        return helper['kind_of'](vol.fs)
    previous = vol.tell()
    try:
        # Linux swap stores its ten-byte magic at the end of the header page.
        for page_size in (4096, 8192, 16384, 32768, 65536):
            if page_size <= vol.size:
                vol.seek(page_size - 10)
                if vol.read(10) == b'SWAPSPACE2':
                    return 'swap'
    except OSError:
        pass
    finally:
        vol.seek(previous)
    return 'unknown'


def filesystem_label(kind):
    return 'Linux swap (SWAPSPACE2)' if kind == 'swap' else kind


def image_details(path, target, kinds):
    suffix = path.suffix.lower()
    readers = {'.vdi': 'ext::vm::vdi', '.vmdk': 'ext::vm::vmdk',
               '.dmg': 'ext::osx::dmg'}
    lines = [f"Reader {readers.get(suffix, 'ext::disk::image')}",
             f"Dissect Target {package_version('dissect.target')}"]
    with path.open('rb') as stream:
        header = stream.read(4096)
    if suffix == '.vdi' and header[64:68] == bytes.fromhex('7f10dabe'):
        version = int.from_bytes(header[68:72], 'little')
        lines.append(f"VDI version {version >> 16}.{version & 65535}")
    elif suffix == '.vmdk':
        descriptor = re.search(rb'(?m)^version\s*=\s*(\d+)', header)
        if descriptor:
            lines.append(f"VMDK descriptor version {int(descriptor[1])}")
        elif header[:4] in (b'KDMV', b'COWD'):
            lines.append(f"VMDK header version {int.from_bytes(header[4:8], 'little')}")
    tables = {type(vol.vs._disk.scheme).__name__.upper() for vol in target.volumes
              if getattr(getattr(vol.vs, '_disk', None), 'scheme', None) is not None}
    lines.append('Partition table  ' + (', '.join(sorted(tables)) or 'none detected'))
    for vol in target.volumes:
        kind = filesystem_label(kinds[id(vol)])
        lines.extend([f"Partition {vol.number}  {kind}", *partition_geometry(vol)])
    return lines


def serve(path, source, helper, enabled, password):
    from dissect.target import Target, volume
    from dissect.target.helpers import keychain
    from dissect.target.exceptions import FilesystemError

    # The worker reports errors on stdout. Keep reader logs and secrets off the TUI.
    logging.disable(logging.CRITICAL)
    if password:
        keychain.register_key(keychain.KeyType.PASSPHRASE, password, is_wildcard=True)
        keychain.register_key(keychain.KeyType.RECOVERY_KEY, password, is_wildcard=True)
    progress("detecting fs")
    target = Target.open(path)
    volumes = {}
    for index, fs in enumerate(target.filesystems, 1):
        kind = helper['kind_of'](fs)
        if kind in enabled and kind != 'apfs-container':
            volumes[f'{index}-{kind}'] = fs
    kinds = {id(vol): volume_kind(vol, helper) for vol in target.volumes}
    details = image_details(source, target, kinds)
    for name, fs in volumes.items():
        kind = name.split('-', 1)[1]
        version = ''
        if kind == 'ntfs':
            from dissect.ntfs.c_ntfs import ATTRIBUTE_TYPE_CODE

            try:
                with fs.ntfs.mft.get(3).open(attr_type=ATTRIBUTE_TYPE_CODE.VOLUME_INFORMATION) as stream:
                    data = stream.read(10)
                if len(data) == 10:
                    version = f"  NTFS version {data[8]}.{data[9]}"
            except Exception:
                # Optional volume metadata must not prevent browsing.
                pass
        details.append(f"Filesystem {name}  fs::{kind}{version}")
    print(json.dumps({'details': details}), flush=True)
    unlocked = {id(vol.raw) for vol in target.volumes if getattr(vol.vs, '__type__', '') in ('luks', 'bitlocker')}
    if any(id(vol) not in unlocked and volume.is_encrypted(vol) for vol in target.volumes):
        print(json.dumps({'locked': 'Volume password rejected or unsupported' if password
                          else 'Encrypted volume requires a password'}), flush=True)
        return
    browsable = {id(fs): name for name, fs in volumes.items()}
    partitions = [[name, stat.S_IFDIR, 0, 0] for name in volumes]
    represented = set(volumes)
    raw_partitions = {}
    for vol in target.volumes:
        if vol.fs is not None and id(vol.fs) in browsable:
            raw_partitions.setdefault(browsable[id(vol.fs)], vol)
            continue
        kind = kinds[id(vol)]
        name = f'{vol.number}-swap' if kind == 'swap' else f'partition-{vol.number}-{kind}'
        if name in represented:
            name += f'-{vol.offset}'
            if name in represented:
                continue
        represented.add(name)
        partitions.append([name, stat.S_IFBLK, partition_bounds(vol)[1], 0])
        raw_partitions[name] = vol
    print(json.dumps({"partition_details": {
        name: [f"Filesystem: {filesystem_label(kinds[id(vol)])}",
               *partition_geometry(vol)]
        for name, vol in raw_partitions.items()
    }}), flush=True)
    progress(f"found {len(partitions)} partition(s)")
    stream_key = None
    with ExitStack() as reads:
        for line in sys.stdin:
            try:
                action, name, offset, size = json.loads(line)
                if name == '/':
                    progress(f"listing {len(partitions)} partition(s)")
                    print(json.dumps({'data': partitions}), flush=True)
                    continue
                partition, _, rest = name.lstrip('/').partition('/')
                if action == 'read_partition' and not rest:
                    vol = raw_partitions[partition]
                    if offset < 0 or not 0 <= size <= 65536:
                        raise ValueError('Invalid partition read range')
                    start, length, _ = partition_bounds(vol)
                    size = min(size, max(0, length - offset))
                    if not size:
                        data = b''
                    elif getattr(vol.vs, '_disk', None) is not None:
                        vol.vs.fh.seek(start + offset)
                        data = vol.vs.fh.read(size)
                    else:
                        vol.seek(offset)
                        data = vol.read(size)
                    send_bytes(data)
                    continue
                fs = volumes[partition]
                name = '/' + rest
                entry = fs.path(name)
                if action == 'readlink':
                    if not stat.S_ISLNK(entry.lstat().st_mode):
                        raise ValueError('Only symbolic links have a link target')
                    target = str(entry.readlink())
                    try:
                        resolved = str(entry.resolve(strict=True))
                    except (OSError, FilesystemError, RuntimeError):
                        resolved = None
                    result = [target, '/' + partition + resolved if resolved else None]
                elif action == 'list':
                    if name == "/":
                        progress(f"reading {partition} root")
                    result = []
                    for child in entry.iterdir():
                        if child.name in ('', '.', '..') or '/' in child.name:
                            continue
                        if name == "/" and len(result) and len(result) % 100 == 0:
                            progress(f"reading root ({len(result)} entries)")
                        try:
                            info = child.lstat()
                        except (OSError, FilesystemError):
                            # NTFS metadata like $Secure may lack a default stream.
                            result.append([child.name, 0, 0, 0])
                            continue
                        result.append([child.name, info.st_mode, info.st_size, info.st_mtime or 0])
                elif action == 'read':
                    if stream_key != (partition, name):
                        reads.close()
                        stream_key = None
                        if not stat.S_ISREG(entry.lstat().st_mode):
                            raise ValueError('Only regular files can be read')
                        stream = reads.enter_context(entry.open('rb'))
                        stream_key = (partition, name)
                    if stream.tell() != offset:
                        stream.seek(offset)
                    send_bytes(stream.read(size))
                    continue
                else:
                    raise ValueError('Unknown image reader request')
                reply = {'data': result}
            except Exception as exc:
                reply = {'error': str(exc)}
            print(json.dumps(reply), flush=True)


if __name__ == '__main__':
    source = Path(sys.argv[1])
    helper = runpy.run_path(sys.argv[2])
    password = json.loads(sys.stdin.readline())
    original_source = source
    try:
        with tempfile.TemporaryDirectory() as directory:
            if source.suffix.lower() == '.dmg' and source.stat().st_size >= 512:
                with source.open('rb') as stream:
                    stream.seek(-512, 2)
                    if stream.read(4) == b'koly':
                        progress("decoding DMG")
                        raw = Path(directory) / 'decoded.img'
                        helper['run'](['qemu-img', 'convert', '-f', 'dmg', '-O', 'raw', source, raw])
                        source = raw
            serve(source, original_source, helper, set(sys.argv[3:]), password)
    except Exception as exc:
        print(json.dumps({'error': str(exc)}), flush=True)
