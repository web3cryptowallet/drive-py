"""Shift+W creates a note in the current folder. Edit .note and .notes files with Enter or w. Type [] title to add a task. Tab switches panes, Space toggles completion in the tree and Ctrl+S saves LiveComment blocks."""

# READ NOTE FILES AND RECOGNIZE TASK HEADINGS [
from dataclasses import dataclass
import os
import re
import stat
from tempfile import NamedTemporaryFile

from vfs.plugins import TreeDocument

TAG = re.compile(r'^(\s*#\s*)(\+\s+)?([^\[\]]+?)\s+([\[\]])\s*$')
SHORT = re.compile(r'^(\s*)\[([ +]?)\]\s*(.+?)\s*$')
# READ NOTE FILES AND RECOGNIZE TASK HEADINGS ]
# KEEP TREE ENTRIES LINKED TO THEIR SOURCE LINES [
@dataclass
class Note:
    title: str
    done: bool
    depth: int
    line: int
    end: int | None = None
    short: bool = False

    @property
    def label(self):
        return '  ' * self.depth + ('[+] ' if self.done else '[ ] ') + self.title
# KEEP TREE ENTRIES LINKED TO THEIR SOURCE LINES ]
# INDEX NESTED BLOCKS AND FREEFORM TASKS WITHOUT CHANGING THE BUFFER [
def parse(text):
    notes, stack = [], []
    short = None
    lines = text.split('\n')
    for index, line in enumerate(lines):
        tag = TAG.fullmatch(line)
        item = SHORT.fullmatch(line)
        if not tag and not (item and item[3].strip()):
            continue
        if short:
            short.end = index
            short = None
        if item:
            short = Note(item[3].strip(), item[2] == '+', len(stack), index, short=True)
            notes.append(short)
        elif tag[4] == '[':
            note = Note(tag[3].strip(), bool(tag[2]), len(stack), index)
            stack.append(note)
            notes.append(note)
        elif stack and stack[-1].title == tag[3].strip():
            stack.pop().end = index
    if short:
        short.end = len(lines) - int(text.endswith('\n'))
    return notes
# INDEX NESTED BLOCKS AND FREEFORM TASKS WITHOUT CHANGING THE BUFFER ]
# WRITE MATCHING LIVECOMMENT TAGS AROUND SHORTHAND TASK BODIES [
def expand(text):
    lines = text.split('\n')
    for note in reversed(parse(text)):
        if not note.short:
            continue
        if '[' in note.title or ']' in note.title:
            raise ValueError('Remove brackets from the task title on line ' + str(note.line + 1))
        indent = SHORT.fullmatch(lines[note.line])[1]
        prefix = indent + '# ' + ('+ ' if note.done else '') + note.title
        lines[note.line] = prefix + ' ['
        lines.insert(note.end, prefix + ' ]')
    return '\n'.join(lines)
# WRITE MATCHING LIVECOMMENT TAGS AROUND SHORTHAND TASK BODIES ]
# EDIT TASKS AND SAVE ONLY IF THE ORIGINAL FILE IS UNCHANGED [
class Notes(TreeDocument):
    entries = staticmethod(parse)

    def __init__(self, path):
        if path.suffix.lower() not in ('.note', '.notes') or not path.is_file():
            raise ValueError('Select a .note or .notes file')
        self.path = path.resolve(strict=True)
        self.original = self.path.read_bytes()
        self.bom = self.original.startswith(b'\xef\xbb\xbf')
        self.newline = '\r\n' if b'\r\n' in self.original else '\n'
        self.text = self.original.decode('utf-8-sig').replace('\r\n', '\n')

    def toggle(self, text, note):
        lines = text.split('\n')
        if note.short:
            lines[note.line] = re.sub(r'\[[ +]?\]', '[]' if note.done else '[+]',
                                      lines[note.line], count=1)
        else:
            for index in (note.line, note.end):
                if index is not None:
                    tag = TAG.fullmatch(lines[index])
                    lines[index] = tag[1] + ('' if note.done else '+ ') + note.title + ' ' + tag[4]
        return '\n'.join(lines)

    def save(self, text):
        content = expand(text)
        data = content.replace('\n', self.newline).encode('utf-8-sig' if self.bom else 'utf-8')
        if self.path.read_bytes() != self.original:
            raise ValueError('File changed on disk. Copy your edits before reopening.')
        if data != self.original:
            mode = stat.S_IMODE(self.path.stat().st_mode)
            temp = NamedTemporaryFile(dir=self.path.parent, delete=False)
            try:
                with temp:
                    temp.write(data)
                    temp.flush()
                    os.fchmod(temp.fileno(), mode)
                os.replace(temp.name, self.path)
            finally:
                if os.path.exists(temp.name):
                    os.unlink(temp.name)
        self.original = data
        self.text = content
        return content
# EDIT TASKS AND SAVE ONLY IF THE ORIGINAL FILE IS UNCHANGED ]
# CREATE A NEW NOTE WITHOUT OVERWRITING EXISTING FILES [
def create_note(path):
    if path.suffix.lower() not in ('.note', '.notes'):
        path = path.with_name(path.name + '.note')
    with path.open('xb'):
        pass
    return Notes(path)
# CREATE A NEW NOTE WITHOUT OVERWRITING EXISTING FILES ]
# OPEN THE NOTES EDITOR FROM FILES [
def register(api):
    for suffix in ('.note', '.notes'):
        api.file_type(suffix, 'LiveComment notes', reader=Notes)
    api.command('w', 'Edit selected notes file', Notes)
    api.command('W', 'Create a new .note in this folder (Shift+W)', create_note, new_file=True)
# OPEN THE NOTES EDITOR FROM FILES ]
