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
MAX_DIFF_INPUT_LINES = 5000  # difflib is quadratic: past this (or MAX_DIFF_INPUT_BYTES) a file is not diffed
MAX_DIFF_INPUT_BYTES = 512 * 1024
MAX_LINE_CHARS = 1000
MAX_REPORT_INPUT_BYTES = 2 * 1024 * 1024  # across the whole report, both sides
MAX_REPORT_INPUT_LINES = 50000
LINE_SUFFIX = '\u2026[truncated]'


def is_text(path):
    return path.lower().endswith(TEXT_EXTENSIONS)


def sha(data):
    return hashlib.sha256(data).hexdigest() if data is not None else 'none'


def decode(data):
    return data.decode('utf-8', errors='replace')


def build_report(new_files, previous_files, lint, scan):
    previous_files = previous_files or {}
    added = sorted(set(new_files) - set(previous_files))
    removed = sorted(set(previous_files) - set(new_files))
    changed = sorted(p for p in set(new_files) & set(previous_files) if new_files[p] != previous_files[p])
    unchanged = len(set(new_files) & set(previous_files)) - len(changed)

    diffs, binaries, truncated, total = {}, [], False, 0
    input_bytes = input_lines = 0
    status = {**dict.fromkeys(added, 'added'), **dict.fromkeys(changed, 'changed'), **dict.fromkeys(removed, 'removed')}
    for path in sorted(status):
        data = new_files.get(path, b'') if status[path] != 'removed' else previous_files[path]
        if not is_text(path):
            binaries.append({'path': path, 'sha256': hashlib.sha256(data).hexdigest(), 'size': len(data),
                             'status': status[path]})
            continue
        old_bytes, new_bytes = previous_files.get(path), new_files.get(path)
        hashes = f'old sha256 {sha(old_bytes)}, new sha256 {sha(new_bytes)}'
        sizes = [len(x) for x in (old_bytes or b'', new_bytes or b'')]
        counts = [x.count(b'\n') + 1 if x else 0 for x in (old_bytes or b'', new_bytes or b'')]
        lines = []
        if (max(counts) > MAX_DIFF_INPUT_LINES or max(sizes) > MAX_DIFF_INPUT_BYTES
                or total >= MAX_TOTAL_LINES
                or input_bytes + sum(sizes) > MAX_REPORT_INPUT_BYTES
                or input_lines + sum(counts) > MAX_REPORT_INPUT_LINES):
            lines.append(f'[diff skipped: file too large or report budget used \u2014 {hashes}]')
            truncated = True
        else:
            input_bytes += sum(sizes)
            input_lines += sum(counts)
            old, new = decode(old_bytes or b'').splitlines(), decode(new_bytes or b'').splitlines()
            for line in difflib.unified_diff(old, new, fromfile=f'a/{path}', tofile=f'b/{path}', lineterm=''):
                if len(lines) >= MAX_FILE_LINES or total + len(lines) >= MAX_TOTAL_LINES:
                    truncated = True
                    break
                if len(line) > MAX_LINE_CHARS:
                    line = line[:MAX_LINE_CHARS] + LINE_SUFFIX
                    truncated = True
                lines.append(line)
            if not lines and status[path] == 'changed':
                lines.append(f'[bytes differ but text is identical after decoding \u2014 {hashes}]')
        total += len(lines)
        diffs[path] = lines

    return {
        'added': added, 'changed': changed, 'removed': removed, 'unchanged_count': unchanged,
        'binaries': binaries, 'diffs': diffs, 'truncated': truncated,
        'lint': [item.as_dict() for item in lint],
        'scan': {'clean': bool(scan.clean), 'signature': scan.signature},
    }
