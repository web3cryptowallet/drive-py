"""Read directories and file ranges in a dedicated Dissect interpreter."""
import base64
import json
from pathlib import Path
import runpy
import stat
import sys
import tempfile


def progress(message):
    print(json.dumps({"progress": message}), flush=True)


def serve(path, helper, enabled):
    from dissect.target import Target
    from dissect.target.exceptions import FilesystemError

    progress("detecting filesystems")
    target = Target.open(path)
    volumes = {}
    for index, fs in enumerate(target.filesystems, 1):
        kind = helper['kind_of'](fs)
        if kind in enabled and kind != 'apfs-container':
            volumes[f'{index}-{kind}'] = fs
    if not volumes:
        raise ValueError('No supported filesystem found in image')
    progress(f"found {len(volumes)} filesystem(s)")
    for line in sys.stdin:
        try:
            action, name, offset, size = json.loads(line)
            if len(volumes) == 1:
                fs = next(iter(volumes.values()))
            elif name == '/':
                print(json.dumps({'data': [[key, stat.S_IFDIR, 0, 0] for key in volumes]}), flush=True)
                continue
            else:
                volume, _, rest = name.lstrip('/').partition('/')
                fs = volumes[volume]
                name = '/' + rest
            entry = fs.path(name)
            if action == 'list':
                if name == "/":
                    progress(f"reading {next(iter(volumes))} root")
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
            else:
                if not stat.S_ISREG(entry.lstat().st_mode):
                    raise ValueError('Only regular files can be read')
                with entry.open('rb') as stream:
                    stream.seek(offset)
                    result = base64.b64encode(stream.read(size)).decode('ascii')
            reply = {'data': result}
        except Exception as exc:
            reply = {'error': str(exc)}
        print(json.dumps(reply), flush=True)


if __name__ == '__main__':
    source = Path(sys.argv[1])
    helper = runpy.run_path(sys.argv[2])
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
            serve(source, helper, set(sys.argv[3:]))
    except Exception as exc:
        print(json.dumps({'error': str(exc)}), flush=True)
