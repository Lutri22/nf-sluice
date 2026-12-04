# Releasing nf-sluice

Pushing a tag such as `v0.1.0` runs [`.github/workflows/release.yml`](.github/workflows/release.yml). It:

1. checks that the tag matches `nf_sluice/__init__.py` and that `CHANGELOG.md` gives that version a date;
2. runs the tests and builds the package;
3. publishes the package to **PyPI**, so `pipx install nf-sluice` works;
4. publishes the **container images** `ghcr.io/lutri22/nf-sluice` (Cloud Run) and `ghcr.io/lutri22/nf-sluice-head` (Google Batch), tagged with the version and `latest`;
5. creates a **GitHub release** with that version's changelog section and the package files.

## One-time setup

**PyPI (trusted publishing, no API token stored anywhere):**
1. Sign in at <https://pypi.org> (create an account if needed, and turn on two-factor authentication).
2. Go to *Your projects → Publishing → Add a new pending publisher*, and enter:
   - PyPI project name: `nf-sluice`
   - Owner: `Lutri22`, repository: `nf-sluice`
   - Workflow name: `release.yml`
   - Environment name: `pypi`
3. On GitHub, go to *Settings → Environments → New environment* and name it `pypi`. Optionally, add yourself under *Required reviewers*, so each PyPI upload waits for your click.

**Container images:** after the first release, open each package under *your profile → Packages* (`nf-sluice` and `nf-sluice-head`), and in *Package settings* set **visibility to Public**. GitHub creates new packages as private, and `deploy.sh IMAGE_TAG=…` needs them public, as does anyone pulling them.

## Each release

1. Make sure `main` is green.
2. Set the version in `nf_sluice/__init__.py`, if it isn't already.
3. In `CHANGELOG.md`, change `## [X.Y.Z] - Unreleased` to today's date, e.g. `## [0.1.0] - 2026-12-10`, and start a new empty `Unreleased` section above it for the next version.
4. Commit that through a pull request as usual, then on the updated `main`:
   ```bash
   git switch main && git pull
   git tag v0.1.0
   git push origin v0.1.0
   ```
5. Watch *Actions → release*. When it's done, check the PyPI page, the two packages and the GitHub release.

If something fails before anything is published, fix it, delete the tag (`git push --delete origin v0.1.0 && git tag -d v0.1.0`) and tag again. Once a version is on PyPI it can't be uploaded again, so a fix after that needs the next patch version (`0.1.1`).
