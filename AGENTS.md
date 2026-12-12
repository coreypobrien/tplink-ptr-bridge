# Contributor instructions

- Maintain compatibility with Python 3.10. Run `python -m unittest discover -s tests -v` from the repo root.
- Keep DNS bound to loopback. Publish PTRs only for active clients with unambiguous IP ownership in the configured IPv4 subnet.
- Preserve assigned names across polls and restarts. A pinned name changes owners only through an explicit alias configuration change.
- Use synthetic data in tests and examples. Keep live router snapshots, MAC addresses, hostnames, and generated databases out of Git. Keep credentials in `secrets/` or outside the checkout.
