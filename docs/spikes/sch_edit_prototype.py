"""Spike (2026-12-09): in-place text edits of a KiCad-saved .kicad_sch that keep KiCad's formatting. Prototype only;
the real editor comes with the generator (docs/IRONA_NEXT.md §4, spike results)."""
import re, sys, uuid
from pathlib import Path

def symbol_block(text, ref):
    """(start, end) of the placed (symbol ...) whose Reference property is ref. Paren-matched, string-aware."""
    for m in re.finditer(r'\n\t\(symbol\n\t\t\(lib_id', text):
        start = m.start() + 2
        end = _close(text, start)
        if re.search(r'\(property "Reference" "%s"' % re.escape(ref), text[start:end]):
            return start, end
    raise KeyError(ref)

def _close(text, start):
    depth, i, instr = 0, start, False
    while True:
        c = text[i]
        if instr:
            if c == '\\': i += 1
            elif c == '"': instr = False
        elif c == '"': instr = True
        elif c == '(': depth += 1
        elif c == ')':
            depth -= 1
            if depth == 0: return i + 1
        i += 1

def set_property(text, ref, name, value):
    s, e = symbol_block(text, ref)
    blk = text[s:e]
    new, n = re.subn(r'(\(property "%s" )"[^"]*"' % re.escape(name), lambda m: m.group(1) + '"%s"' % value, blk, count=1)
    assert n == 1, (ref, name)
    return text[:s] + new + text[e:]

def add_label(text, name, x, y, angle=0):
    lab = ('\t(label "%s"\n\t\t(at %g %g %g)\n\t\t(effects\n\t\t\t(font\n\t\t\t\t(size 1.27 1.27)\n\t\t\t)\n'
           '\t\t\t(justify left bottom)\n\t\t)\n\t\t(uuid "%s")\n\t)\n' % (name, x, y, angle, uuid.uuid4()))
    i = re.search(r'\n\t\(symbol\n\t\t\(lib_id', text).start() + 1  # KiCad writes labels before symbols
    return text[:i] + lab + text[i:]

def clone_part(text, ref, new_ref, dx, dy):
    s, e = symbol_block(text, ref)
    blk = text[s:e]
    at = re.search(r'\(at ([\d.\-]+) ([\d.\-]+) ([\d.\-]+)\)', blk)
    x, y = float(at.group(1)) + dx, float(at.group(2)) + dy
    blk = re.sub(r'\(at ([\d.\-]+) ([\d.\-]+) ([\d.\-]+)\)', lambda m: '(at %g %g %s)' % (float(m.group(1)) + dx, float(m.group(2)) + dy, m.group(3)), blk)
    blk = blk.replace('"%s"' % ref, '"%s"' % new_ref)
    blk = re.sub(r'\(uuid "[0-9a-f\-]+"\)', lambda m: '(uuid "%s")' % uuid.uuid4(), blk)
    return text[:e] + '\n\t' + blk + text[e:], x, y
