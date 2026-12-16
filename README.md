# ha-chereveco

Home Assistant as the backup store for chereveco's
settings ring: a complete, lasting copy of each site's settings, kept up to date by the site's
hub board, from which a site can be restored when every board has been wiped.

Work in progress: see chereveco's `docs/ring-protocol.md` (sections 10-12) and ADR 0022.

## Development

Everything (Python 3.14, uv's cache, the virtual environment) lives in `.toolchain/`, which git
ignores. Install uv with Homebrew, then:

    bin/uv sync
    bin/uv run pytest

`custom_components/chereveco/ring/` is a copy of chereveco's `tools/ring/`: change it there and
copy it across. chereveco's `bin/test-host` checks the two are identical.
