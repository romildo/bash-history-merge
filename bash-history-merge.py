#!/usr/bin/env python3
"""Bash history maintenance for Linux, Python 3.9+.
  --version                       show the development version
  check FILE ...                  report only (100-line review threshold)
  merge FILE ... --output DIR     offline recovery (10-line default)
  compact [--dry-run] [--backup] [--quiet] FILE
  bash-init                       generate sourceable hooks for Bash 5.1+
Original offline syntax is retained. No arguments = read-only report.

Default inputs are ~/.bash_history, its ~ backup and dated snapshots, newest
filename first. Explicit paths replace this list. Put current history first.
--output DIR creates a NEW private directory with a Bash candidate, unresolved
lines in review.jsonl, and a map of ambiguous spans. No command is executed.
NULs, damaged final lines and unsupported markers quarantine their whole span.
damage.json lists file, line and reason. Input files remain the raw archive.
Use --boundary only after confirming the first trusted marker in a mixed file.
Review files contain private shell history. Never source any output.

Only use --include after local review. Give a text file containing one integer
review ID per line, each confirmed to represent one complete standalone command.
A changed input can change IDs. Keep the first line of selection.txt
to bind the selection to the exact scan. Approved undated
commands get the synthetic timestamp #1, so they sort before known history.
"""
import argparse
import datetime
import fcntl
import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import sys
import tempfile
from pathlib import Path
from typing import BinaryIO, Optional

VERSION = '0.1.0-dev'
STAMP = re.compile(rb'#([0-9]{9,11})')
DATED = re.compile(r'\.bash_history\.\d{4}-\d\d-\d\d[.].+')


def snapshots(home: Path) -> list[Path]:
    return [home / '.bash_history', home / '.bash_history~'] + sorted(
        (p for p in home.iterdir() if DATED.fullmatch(p.name)), reverse=True)


def problem(line: bytes) -> Optional[str]:
    if b'\0' in line:
        return 'NUL'
    if b'\n' in line:
        return 'missing final newline'
    if re.match(rb'#[0-9]', line):
        return 'marker-like line'
    return None


def blocks(path, digest, damage, boundary, probe):
    # A trailing LF inside a stored line flags an unterminated final fragment.
    first = []
    total = 0
    boundary_seen = False

    start, stamp, lines = 1, None, []
    with path.open('rb') as f:
        before = os.fstat(f.fileno())
        for number, raw in enumerate(f, 1):
            digest.update(raw)
            if number == probe:
                exact = bool(STAMP.fullmatch(raw.rstrip(b'\n')) or raw == b'#1\n')
                print(f'  {path.name}:{probe}: exact marker={exact}, NUL count={raw.count(bytes(1))}')
            if not raw.endswith(b'\n'):
                damage.append((str(path), number, 'missing final newline'))
                lines.append(raw + b'\n')
                continue
            line = raw[:-1]
            marker = STAMP.fullmatch(line) or line == b'#1'
            if marker:
                total += 1
                if len(first) < 4:
                    first.append(number)
                if number == boundary:
                    boundary_seen = True
            if marker and number >= boundary:
                if lines or stamp is not None:
                    yield start, stamp, lines
                start, stamp, lines = number + 1, int(line[1:]), []
            else:
                if not marker and problem(line):
                    damage.append((str(path), number, problem(line)))
                lines.append(line)
        if lines or stamp is not None:
            yield start, stamp, lines
        if boundary and not boundary_seen:
            raise ValueError(f'{path}:{boundary}: no exact timestamp marker here')
        if boundary or (first and first[0] > 1) or not first:
            print(f'  {path.name}: first exact marker lines {first}, total {total:,}')
        after = os.fstat(f.fileno())
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ValueError(f'{path}: file changed during scan, retry')


def compact_bytes(data: bytes) -> tuple[bytes, int, int]:
    """Strict path. Never use recovery's skip/quarantine policy in place."""
    if not data:
        return data, 0, 0
    if b'\0' in data or not data.endswith(b'\n'):
        raise ValueError('NUL or unterminated line; refusing compaction')
    latest = {}
    count = 0
    start = None
    stamp = None

    def finish(end: int) -> None:
        nonlocal count
        command = data[start:end]
        if not command.strip():
            raise ValueError(f'empty record at byte {start}; use offline recovery')
        if len(command) > 16384 or command.count(b'\n') > 100:
            raise ValueError(f'oversized record at byte {start}; use offline recovery')
        count += 1
        rank = (stamp, count)
        if command not in latest or rank > latest[command]:
            latest[command] = rank

    for match in re.finditer(rb'(?m)^#[0-9][^\n]*\n', data):
        raw = match[0][:-1]
        if not (STAMP.fullmatch(raw) or raw == b'#1') or raw.startswith(b'#0'):
            raise ValueError(f'ambiguous marker at byte {match.start()}')
        if start is not None:
            finish(match.start())
        elif match.start():
            raise ValueError('legacy prefix; use offline recovery')
        start = match.end()
        stamp = int(raw[1:])
    if start is None:
        raise ValueError('no timestamps; use offline recovery')
    finish(len(data))
    result = b''.join(b'#%d\n' % latest[c][0] + c for c in sorted(latest, key=latest.get))
    return result, count, len(latest)


def revision(s: os.stat_result) -> tuple[int, ...]:
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


def write_sync(file: BinaryIO, data: bytes) -> None:
    file.write(data)
    file.flush()
    os.fsync(file.fileno())


def compact(path: Path, *, dry_run: bool, backup: bool, quiet: bool) -> None:
    """All appenders must use this same permanent sidecar lock."""
    lock = os.open(str(path) + '.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(lock, 'r+b') as guard:
        if not stat.S_ISREG(os.fstat(lock).st_mode):
            raise ValueError('expected regular lock file')
        fcntl.flock(guard, fcntl.LOCK_EX)
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid():
            raise ValueError('expected a regular, singly linked history owned by this user')
        mode = stat.S_IMODE(info.st_mode)
        if mode != 0o600:
            raise ValueError('expected private history permissions (0600)')
        data = path.read_bytes()
        result, count, unique = compact_bytes(data)
        changed = data != result
        if not quiet:
            print(f'{count:,} records, {unique:,} unique, {count - unique:,} duplicates; '
                  f'{len(data):,} -> {len(result):,} bytes')
        if not changed or dry_run:
            if not quiet:
                print('Would rewrite' if changed else 'Unchanged')
            return
        f = tempfile.NamedTemporaryFile(dir=path.parent, prefix='.history-', delete=False)
        tmp = Path(f.name)
        try:
            with f:
                if os.fstat(f.fileno()).st_gid != info.st_gid:
                    os.fchown(f.fileno(), -1, info.st_gid)
                os.fchmod(f.fileno(), mode)
                write_sync(f, result)
            if backup:
                suffix = datetime.datetime.now().strftime('.%Y-%m-%d.%H:%M:%S.%f')
                backup_path = path.with_name(path.name + suffix)
                with backup_path.open('xb') as out:
                    os.fchmod(out.fileno(), mode)
                    write_sync(out, data)
                if not quiet:
                    print('Backup:', backup_path)
            if revision(path.lstat()) != revision(info):
                raise ValueError('history changed while locked; refusing replacement')
            os.replace(tmp, path)
            directory = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
            if not quiet:
                print('Updated:', path)
        finally:
            tmp.unlink(missing_ok=True)


def bash_init() -> None:
    """Print Bash code once at installation/build time. No Python at prompt time."""
    flock = shutil.which('flock')
    if not flock:
        raise ValueError('flock required')
    code = r"""
[[ $- == *i* ]] || return 0
if ! declare -F __bhm_history_flush >/dev/null; then
  __bhm_history_flush() {
    [[ -n ${HISTFILE-} && $HISTFILE != /dev/null ]] || return 0
    {
      @FLOCK@ -x 9 || return 1
      builtin history -a || return 1
    } 9>>"$HISTFILE.lock"
  }

  __bhm_history_exit() {
    [[ -n ${HISTFILE-} && $HISTFILE != /dev/null ]] || return 0
    __bhm_history_flush || return 1
    [[ -s $HISTFILE ]] || return 0
    @PYTHON@ @SCRIPT@ compact --quiet -- "$HISTFILE"
  }

  PROMPT_COMMAND+=(__bhm_history_flush)
  if [[ -z $(trap -p EXIT) ]]; then
    trap __bhm_history_exit EXIT
  else
    printf '%s\n' 'Existing EXIT trap retained; automatic compaction skipped.' >&2
  fi
fi
"""
    print(code.replace('@FLOCK@', shlex.quote(flock))
          .replace('@PYTHON@', shlex.quote(sys.executable))
          .replace('@SCRIPT@', shlex.quote(str(Path(__file__).resolve()))))


def parse_args(argv: list[str]) -> argparse.Namespace:
    """Keep the original snapshot syntax alongside explicit commands."""
    operation = argv[0] if argv and argv[0] in {
        'check', 'merge', 'compact', 'bash-init'
    } else None
    descriptions = {
        'compact': 'Deduplicate timestamped history under FILE.lock.',
        'bash-init': 'Print Bash integration code for the installed executable.',
        'check': 'Report accepted commands and held spans without changing history.',
        'merge': 'Recover snapshots into a new private directory.',
    }
    parser = argparse.ArgumentParser(
        prog=Path(sys.argv[0]).name + (f' {operation}' if operation else ''),
        description=descriptions.get(operation, __doc__),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument('--version', action='version', version=f'bash-history-merge {VERSION}')
    if operation == 'compact':
        parser.add_argument('file', type=Path, nargs='?', default=Path.home() / '.bash_history',
                            help='history file (default: ~/.bash_history, mode 0600)')
        parser.add_argument('--dry-run', action='store_true',
                            help='report changes without writing history (may create FILE.lock)')
        parser.add_argument('--backup', action='store_true', help='save dated copy before replacement')
        parser.add_argument('--quiet', action='store_true', help='only report errors')
    elif operation != 'bash-init':
        parser.add_argument('files', nargs='*', type=Path, help='snapshots, newest first')
        parser.set_defaults(output=None, include=None)
        if operation != 'check':
            parser.add_argument('--output', type=Path, metavar='NEW_DIR',
                                required=operation == 'merge', help='create a recovery directory')
            parser.add_argument('--include', type=Path, metavar='SELECTION',
                                help='approved IDs with the matching scan header')
        parser.add_argument('--max-lines', type=int, default=100 if operation == 'check' else 10,
                            help='hold longer records for review (default: %(default)s)')
        parser.add_argument('--directory', type=Path, default=Path.home(),
                            help='scan snapshots here if no files are specified')
        parser.add_argument('--boundary', metavar='BASENAME:LINE',
                            help='hold lines before a verified timestamp marker')
        parser.add_argument('--probe', type=int, help='inspect a line without printing command text')
    args = parser.parse_args(argv[1:] if operation else argv)
    args.operation = operation
    if getattr(args, 'max_lines', 1) < 1:
        parser.error('max-lines must be positive')
    return args


def main() -> None:
    args = parse_args(sys.argv[1:])
    if args.operation == 'bash-init':
        bash_init()
    elif args.operation == 'compact':
        compact(args.file, dry_run=args.dry_run, backup=args.backup, quiet=args.quiet)
    else:
        recover(args)


def recover(args: argparse.Namespace) -> None:
    """Compare snapshots and optionally write a separate recovery candidate."""
    operation = args.operation
    paths = args.files or [p for p in snapshots(args.directory) if p.is_file()]
    if not paths:
        raise ValueError('no snapshots found')
    boundary = 0
    target = None
    if args.boundary:
        name, _, value = args.boundary.rpartition(':')
        matches = [p for p in paths if p.name == name]
        if len(matches) != 1 or not value.isdecimal() or int(value) < 1:
            raise ValueError('boundary must identify one input and a positive line')
        target, boundary = matches[0], int(value)
    best, spans, damage = {}, [], []
    digest = hashlib.sha256(repr(('v2', args.max_lines, args.boundary)).encode())
    print('  Records   New keys   Held spans   File')
    for index, path in enumerate(paths):
        digest.update(b'\0' + os.fsencode(path) + b'\0')
        count, old, held = 0, len(best), len(spans)
        prev = len(damage)
        seen = set()
        multi = inversions = prior = 0
        first_marker = boundary if path == target else 0
        for start, stamp, lines in blocks(path, digest, damage, first_marker, args.probe):
            if stamp is None or len(lines) > args.max_lines or not lines:
                spans.append((path, start, stamp, lines))
                continue
            cmd = b'\n'.join(lines)
            if not cmd.strip() or len(cmd) > 16384 or any(map(problem, lines)):
                spans.append((path, start, stamp, lines))
                continue
            if operation == 'check':
                seen.add(cmd)
                multi += len(lines) > 1
                inversions += stamp < prior
                prior = stamp
            count += 1
            # Timestamp first, earlier-listed snapshot wins a tie, then later line.
            rank = (stamp, -index, start)
            if cmd not in best or rank > best[cmd]:
                best[cmd] = rank
        if len(damage) > prev:
            print(f'  {path.name}: {len(damage) - prev:,} suspect lines. First locations:',
                  [(n, reason) for _, n, reason in damage[prev:prev + 5]])
        if index == 0:
            baseline = len(best)
        print(f'{count:9,d} {len(best) - old:10,d} {len(spans) - held:12,d}   {path}')
        if operation == 'check':
            print(f'  Accepted: {len(seen):,} distinct, {count - len(seen):,} duplicates, '
                  f'{multi:,} multiline, {inversions:,} backward timestamp steps')
    print(f'Unique accepted: {len(best):,}. Added beyond first file: {len(best) - baseline:,}.')
    pending = {}
    report = []
    for path, start, stamp, lines in spans:
        matched = 0
        for number, line in enumerate(lines, start):
            if line in best:
                matched += 1
            elif line.strip() and not problem(line):
                pending.setdefault(line, (str(path), number))
        info = dict(file=str(path), first=start, length=len(lines),
                    marker=stamp, exact_line_matches=matched)
        report.append(info)
        print(f'  {path.name} line {start}: {len(lines):,} lines, '
              f'{matched:,} already known as complete commands')
    print(f'Unverified distinct nonblank lines: {len(pending):,}')
    header = '# scan ' + digest.hexdigest()
    selected = set()
    if args.include:
        rows = args.include.read_text().splitlines()
        if not rows or rows[0] != header:
            raise ValueError('selection header mismatch, use the same frozen inputs')
        selected = {int(row) for row in rows[1:] if row.strip()}
        if any(i < 1 or i > len(pending) for i in selected):
            raise ValueError('unknown selection ID')
    if not args.output:
        return
    if not best:
        raise ValueError('no accepted timestamped entries')
    os.umask(0o077)
    out = args.output
    out.mkdir(mode=0o700)
    with (out / 'damage.json').open('x') as f:
        json.dump(damage, f, indent=2)
    with (out / 'spans.json').open('x') as f:
        json.dump(report, f, indent=2)
    with (out / 'review.jsonl').open('x') as f:
        for i, (line, (path, number)) in enumerate(pending.items(), 1):
            print(json.dumps(dict(id=i, file=path, line=number,
                                  text=line.decode('utf8', 'surrogateescape'))), file=f)
    (out / 'selection.txt').write_text(header + '\n')
    temp = out / 'candidate.partial'
    with temp.open('xb') as f:
        for i, line in enumerate(pending, 1):
            if i in selected:
                f.write(b'#1\n' + line + b'\n')
        for cmd in sorted(best, key=best.get):
            f.write(b'#%d\n' % best[cmd][0] + cmd + b'\n')
        f.flush()
        os.fsync(f.fileno())
    temp.rename(out / 'candidate.history')
    print(f'Wrote {len(best) + len(selected):,} entries to {out}/candidate.history')
    print('Held spans are excluded. Compare spans.json and damage.json with the originals.')
    print('Private review files contain raw history. Never source these files.')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError) as error:
        sys.exit(str(error))
