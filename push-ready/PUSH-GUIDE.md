# Push Guide — PRoot installer support (follow-up)

This bundle contains the follow-up changes on top of the already-pushed
`62d76a7`. It adds PRoot test mode and fixes the fresh-install musl runtime.

`changes.patch` was verified with `git apply --check` against the current
`exvhoria/Asanagi-Code@main`.

## Files

| File | Change |
|---|---|
| `install.sh` | PRoot test mode, Alpine musl runtime install, CLI `patchelf`, config backups, `ASANAGI_TARBALL` |
| `README.md` | PRoot test instructions + accurate installer summary |
| `CHANGELOG.md` | Unreleased entries for the above |
| `changes.patch` | Complete diff for the three files |

No other files changed. The previous bundle (English reports, provider config,
emblem deletion) is already on `main`.

## Push

```bash
git clone https://github.com/exvhoria/Asanagi-Code.git
cd Asanagi-Code

git apply --index "/storage/emulated/0/Asanagi Code/push-ready/changes.patch"
git status
git commit -m "feat(installer): add PRoot test mode and fix fresh musl runtime"
git push origin main
```

Or copy `install.sh`, `README.md`, and `CHANGELOG.md` manually, then commit.

## Verify

```bash
bash -n install.sh
git diff --cached --check
```

After pushing, the PRoot flow is:

```bash
proot-distro login ubuntu
curl -fsSL https://raw.githubusercontent.com/exvhoria/Asanagi-Code/main/install.sh | bash
```

It installs the CLI only, reuses the Termux gateway on `127.0.0.1:8123`, and
leaves the distro's original `opencode` untouched.
