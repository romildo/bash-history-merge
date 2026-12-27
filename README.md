# bash-history-merge

One Python 3.9+ script for Linux. Requires Bash 5.1+ and util-linux flock
for prompt and exit hooks. No daemon and no Python package dependencies.

## Test first

    python3 bash-history-merge.py --version
    python3 test-bash-history-merge.py
    python3 bash-history-merge.py check ~/.bash_history
    python3 bash-history-merge.py compact --dry-run ~/.bash_history

Tests use disposable histories. They bypass startup files, keep the child
shells in independent sessions and verify the prompt and exit hooks.
For a local trial, copy history to a private temporary file first.

## NixOS

Keep the checkout beside configuration.nix, e.g. /etc/nixos/bash-history-merge.
For a Git-based flake ensure the source files are tracked. Merge the following
into your existing module and retain your history settings.

```nix
{ pkgs, ... }:
let
  historyMerge = pkgs.callPackage ./bash-history-merge/package.nix { };
in {
  environment.systemPackages = [ historyMerge ];
  programs.bash.interactiveShellInit = ''
    source ${historyMerge}/share/bash-history-merge/init.bash
  '';
}
```

Build locally from the checkout with
`nix-build -E 'with import <nixpkgs> {}; callPackage ./package.nix {}'`.
The derivation runs tests and generates the hooks during installation.
If using flakes use the nixpkgs input of your system instead of NIX_PATH.

## Arch Linux

From the checkout, install the executable locally and generate the hooks:

    install -Dm755 bash-history-merge.py ~/.local/bin/bash-history-merge
    mkdir -p ~/.config/bash
    ~/.local/bin/bash-history-merge bash-init > ~/.config/bash/history-merge.bash

Source ~/.config/bash/history-merge.bash in ~/.bashrc after configuring history.
Regenerate the hooks after upgrading, moving the executable or changing Python
or flock. Start a fresh shell to avoid registering both old and new hooks.

## Integration

Back up your history and finish sessions with old writers before switching.
Remove the previous standalone history -a hook and historymerge EXIT trap.
Keep other PROMPT_COMMAND entries such as __vte_prompt_command, osc7_cwd,
prompt_marker and __lp_set_prompt. Replace only the standalone history -a
registration with the source line. Avoid resetting the entire array. Suggested settings:

```bash
export HISTSIZE=-1
export HISTFILESIZE=-1
export HISTTIMEFORMAT='[%F %T] '
export HISTCONTROL=""
HISTCONTROL+=":ignorespace"  # Skip lines beginning with a space
# HISTCONTROL+=":ignoredups" # Would suppress a fresh timestamp
HISTCONTROL+=":erasedups"    # Remove earlier matches in memory
shopt -s cmdhist histappend
```

Keep your HISTIGNORE policy. Open a new shell and inspect
`trap -p EXIT` and `declare -p PROMPT_COMMAND`. Expect `__bhm_history_exit`
and one `__bhm_history_flush`. Existing EXIT traps are retained and disable
automatic compaction. A later trap can also replace ours. Every writer must
use the same lock and path. Avoid manual history -w on shared history.
Only normal prompt flushes and normal exits are covered. A killed shell can
lose a command before the next prompt. Errors can trigger Bash's own unlocked
fallback save. Navigation in an existing shell remains session-local.

## Commands

Use `bash-history-merge --version` for the installed version and
`bash-history-merge COMMAND --help` for command options. When running from
the checkout, replace `bash-history-merge` with `python3 bash-history-merge.py`.

* `bash-init` prints Bash hooks for the installed script and tool paths.
* `check FILE ...` reports accepted records and held spans without printing commands.
* `merge --output NEW_DIR FILE ...` performs offline recovery. Preserve originals.
  Read --help for review selection, boundaries and legacy handling. A candidate
  omits held records. Private review files can contain secrets. Never source them.
* `compact [--backup] [--quiet] [--dry-run] FILE` locks FILE.lock, keeps the
  greatest timestamp per exact command (last occurrence for ties), orders by
  timestamp and original position and replaces a changed file atomically.
  Dry runs can create the lock. Backups are dated and only created on change.
  The file must be regular, singly linked, owned by you and have exactly
  mode `0600`. Even a read-only file (`0400`) is rejected before replacement.
  Replacement preserves mode and group, not custom extended attributes.
  Compaction refuses legacy prefixes, NULs, incomplete records, blank commands
  and records over 100 lines or 16 KiB. A marker-like line inside a heredoc
  can be indistinguishable from a true timestamp. Keep independent backups.

The review threshold is 100 lines for `check` and 10 for `merge`.
Pass the same `--max-lines` value to both to compare their results.
Without arguments the original read-only snapshot report uses 10 lines. The script never
runs history contents. Keep history, backups and recovery outputs out of Git.

## License

[MIT](LICENSE)
