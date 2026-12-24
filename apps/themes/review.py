"""Review report for a quarantined store-theme upload: a JSON-serialisable diff against the previous version.

SECURITY: every string in the report (paths, diff lines, lint messages) is hostile, uploader-controlled content.
Consumers (the Django admin, templates) MUST autoescape it and never mark it safe. This module only produces data.
The report holds diff lines only; binaries appear by path, SHA-256 and size, never by content.
"""
import difflib
import hashlib

TEXT_EXTENSIONS = ('.html', '.txt', '.css', '.js', '.scss', '.less', '.map')
MAX_FILE_LINES = 2000
MAX_TOTAL_LINES = 20000


def is_text(path):
    return path.lower().endswith(TEXT_EXTENSIONS)


def decode(data):
    return data.decode('utf-8', errors='replace')


def build_report(new_files, previous_files, lint, scan):
    previous_files = previous_files or {}
    added = sorted(set(new_files) - set(previous_files))
    removed = sorted(set(previous_files) - set(new_files))
    changed = sorted(p for p in set(new_files) & set(previous_files) if new_files[p] != previous_files[p])
    unchanged = len(set(new_files) & set(previous_files)) - len(changed)

    diffs, binaries, truncated, total = {}, [], False, 0
    status = {**dict.fromkeys(added, 'added'), **dict.fromkeys(changed, 'changed'), **dict.fromkeys(removed, 'removed')}
    for path in sorted(status):
        data = new_files.get(path, b'') if status[path] != 'removed' else previous_files[path]
        if not is_text(path):
            binaries.append({'path': path, 'sha256': hashlib.sha256(data).hexdigest(), 'size': len(data),
                             'status': status[path]})
            continue
        old = decode(previous_files[path]).splitlines() if path in previous_files else []
        new = decode(new_files[path]).splitlines() if path in new_files else []
        lines = []
        for line in difflib.unified_diff(old, new, fromfile=f'a/{path}', tofile=f'b/{path}', lineterm=''):
            if len(lines) >= MAX_FILE_LINES or total + len(lines) >= MAX_TOTAL_LINES:
                truncated = True
                break
            lines.append(line)
        total += len(lines)
        diffs[path] = lines

    return {
        'added': added, 'changed': changed, 'removed': removed, 'unchanged_count': unchanged,
        'binaries': binaries, 'diffs': diffs, 'truncated': truncated,
        'lint': [item.as_dict() for item in lint],
        'scan': {'clean': bool(scan.clean), 'signature': scan.signature},
    }
