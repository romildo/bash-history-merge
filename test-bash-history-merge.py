"""Run alongside bash-history-merge.py with python3 test-bash-history-merge.py."""
import os
from pathlib import Path
import subprocess as sp
import sys
import tempfile
import unittest
import select
import time
import fcntl

CLI = [sys.executable, str(Path(__file__).with_name('bash-history-merge.py').resolve())]
RAW = b'#1700000003\nA\n#1700000002\nB\n#1700000001\nA\n#1700000002\nC\nD\n'
EXPECTED = b'#1700000002\nB\n#1700000002\nC\nD\n#1700000003\nA\n'

class Tests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = Path(t.name)
        self.h = self.d / 'history file'
        self.h.touch(0o600)

    def run_cli(self, *args, ok=True):
        result = sp.run(CLI + list(args), cwd=self.d, capture_output=True, timeout=10)
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        return result.stdout

    def compact(self, *args, **kw):
        return self.run_cli('compact', *args, self.h, **kw)

    def test_recovery(self):
        self.h.write_bytes(b'legacy\nbad\0\n' + RAW)
        self.run_cli('check', self.h)
        self.run_cli('merge', self.h, '--output', 'first')
        self.assertEqual((self.d/'first/candidate.history').read_bytes(), EXPECTED)
        sel = self.d/'first/selection.txt'
        sel.write_bytes(sel.read_bytes()+b'1\n')
        self.run_cli(self.h, '--output', 'second', '--include', sel)
        self.assertEqual((self.d/'second/candidate.history').read_bytes(), b'#1\nlegacy\n'+EXPECTED)
        self.run_cli('merge', self.h, '--output', 'first', ok=False)

    def test_compact(self):
        self.h.write_bytes(RAW)
        self.compact('--dry-run')
        self.assertEqual(self.h.read_bytes(), RAW)
        self.assertFalse(self.compact('--quiet','--backup'))
        self.assertEqual(self.h.read_bytes(), EXPECTED)
        self.assertEqual(next(self.d.glob('history file.20*')).read_bytes(), RAW)
        self.assertEqual(self.h.stat().st_mode & 0o777, 0o600)
        old = self.h.stat()
        self.compact('--backup')
        self.assertEqual(self.h.stat().st_ino,old.st_ino)
        self.assertEqual(len(list(self.d.glob('history file.20*'))),1)

    def test_read_only_history(self):
        self.h.write_bytes(RAW)
        self.h.chmod(0o400)
        before = self.h.stat()
        self.compact('--backup', ok=False)
        self.assertEqual(self.h.stat().st_ino, before.st_ino)
        self.assertEqual(self.h.stat().st_mode, before.st_mode)
        self.assertEqual(self.h.read_bytes(), RAW)
        self.assertFalse(list(self.d.glob('history file.20*')))

    def test_cli(self):
        self.assertEqual(self.run_cli('--version').strip(), b'bash-history-merge 0.1.0-dev')
        self.run_cli('check', '--output', 'invalid', self.h, ok=False)
        self.run_cli('merge', self.h, ok=False)
        self.run_cli('bash-init', '--help')
        self.assertFalse((self.d / 'invalid').exists())
        self.h.write_bytes(b'#1700000001\n' + b'line\n' * 11)
        self.assertIn(b'1 distinct', self.run_cli('check', self.h))
        self.assertIn(b'0 distinct', self.run_cli('check', '--max-lines=10', self.h))

    def test_reject(self):
        for data in [b'legacy\n'+RAW, RAW+b'#123x\n', RAW+b'bad\0\n', RAW[:-1],
                     RAW+b'#1700000005\n', RAW+b'X\n'*101]:
            self.h.write_bytes(data)
            self.compact(ok=False)
            self.assertEqual(self.h.read_bytes(),data)
        self.h.write_bytes(RAW)
        self.h.chmod(0o644)
        self.compact(ok=False)
        self.h.chmod(0o600)
        link = self.d/'link'
        link.symlink_to(self.h)
        self.run_cli('compact',link,ok=False)
        self.assertEqual(self.h.read_bytes(),RAW)

    def test_wait_for_append(self):
        self.h.write_bytes(RAW)
        with open(str(self.h)+'.lock','a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            p = sp.Popen(CLI+['compact','--quiet',self.h])
            time.sleep(.15)
            self.assertIsNone(p.poll())
            with self.h.open('ab') as f:
                f.write(b'#1700000004\nZ\n')
        self.assertEqual(p.wait(timeout=5),0)
        self.assertEqual(self.h.read_bytes(),EXPECTED+b'#1700000004\nZ\n')

    def shell(self, existing=False):
        # Instrument the function body without replacing the installed trap.
        hooks = self.run_cli('bash-init')
        signature = b'__bhm_history_exit() {'
        self.assertEqual(hooks.count(signature), 1)
        (self.d/'hooks').write_bytes(hooks.replace(
            signature, signature + b'\n    printf __BHM_EXIT__ >&2'))
        rc = self.d/'rc'
        rc.write_text("""
PS1='__BHM_READY__'
HISTSIZE=-1
HISTFILESIZE=-1
HISTTIMEFORMAT='[%F %T] '
HISTCONTROL=:ignorespace:erasedups
shopt -s histappend cmdhist
PROMPT_COMMAND=('true')
""" + ("trap 'touch kept' EXIT\n" if existing else '') + """
source ./hooks
source ./hooks
trap -p EXIT > "trap.$BASHPID"
declare -p PROMPT_COMMAND >> "trap.$BASHPID"

""")
        # Interactive Bash can take foreground control of the caller’s terminal.
        # Isolate each test shell even though its standard streams are pipes.
        p = sp.Popen(['bash','--noprofile','--norc','-i'],cwd=self.d, start_new_session=True,
                     env=dict(HOME=str(self.d), PATH=os.environ['PATH'], HISTFILE=str(self.h),
                              HISTCONTROL='ignorespace', HISTSIZE='-1', HISTFILESIZE='-1',
                              NOSYSBASHRC='1', TERM='dumb', PS1='bootstrap> '),
                     stdin=sp.PIPE,stdout=sp.DEVNULL,stderr=sp.PIPE,bufsize=0)
        def close():
            if p.poll() is None:
                p.kill()
            p.wait()
            p.stdin.close()
            p.stderr.close()
        self.addCleanup(close)
        # --rcfile alone still permits the distribution's system bashrc.
        # A leading space excludes this bootstrap command from the fixture.
        self.prompt(p, b' source ./rc')
        state = (self.d / f'trap.{p.pid}').read_text()
        self.assertIn('touch kept' if existing else '__bhm_history_exit', state)
        self.assertEqual(state.count('__bhm_history_flush'), 1, state)
        self.assertIn('true', state)
        self.assertEqual(os.getsid(p.pid), p.pid, "Bash must have its own session")
        return p

    def prompt(self,p,cmd=None):
        if cmd:
            p.stdin.write(cmd+b'\n')
        log = bytearray()
        while select.select([p.stderr],[],[],10)[0]:
            ch = p.stderr.read(1)
            if not ch:
                break
            log.extend(ch)
            if log.endswith(b'__BHM_READY__'):
                return
        self.fail(f'prompt missing: {log[-1500:]!r}')

    def finish(self, p, status):
        p.wait(timeout=20)
        log = p.stderr.read()
        self.assertEqual(p.returncode, status, log)
        self.assertIn(b"__BHM_EXIT__", log, log)
        self.assertFalse(log.split(b"__BHM_EXIT__",1)[1].strip(), log)

    def test_isolation(self):
        p = self.shell()
        self.prompt(p, b'echo clean')
        self.assertEqual(self.h.read_bytes().splitlines()[1::2], [b'echo clean'])
        p.stdin.close()
        self.finish(p, 0)

    def test_two_shells(self):
        for reverse in [False,True]:
            self.h.write_bytes(b'')
            a,b=self.shell(),self.shell()
            self.prompt(a,b'echo A')
            self.prompt(b,b'echo B')
            self.prompt(a,b'echo C')
            self.assertEqual(self.h.read_bytes().splitlines()[1::2],[b'echo A',b'echo B',b'echo C'])
            self.prompt(b,b'echo A')
            for p in ([b,a] if reverse else [a,b]):
                p.stdin.write(b' exit\n')
                self.finish(p, 0)
            self.assertEqual(self.h.read_bytes().splitlines()[1::2],[b'echo B',b'echo C',b'echo A'])

    def test_concurrent_exit(self):
        shells=[self.shell() for _ in range(5)]
        for i,p in enumerate(shells):
            self.prompt(p,f'echo {i}'.encode())
            self.prompt(p,b'echo shared')
        for p in shells:
            p.stdin.write(b'exit 7\n')
        for p in shells:
            self.finish(p, 7)
        self.assertCountEqual(self.h.read_bytes().splitlines()[1::2],
                              [f'echo {i}'.encode() for i in range(5)]+[b'echo shared',b'exit 7'])

    def test_trap(self):
        p=self.shell(True)
        self.prompt(p,b'echo A')
        p.stdin.close()
        p.wait(timeout=5)
        self.assertTrue((self.d/'kept').exists())
        self.assertIn(b'echo A',self.h.read_bytes())

if __name__=='__main__':
    unittest.main(verbosity=2)
