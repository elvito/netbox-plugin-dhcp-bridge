# NetBox DHCP Bridge

NetBox DHCP Bridge connects
[netbox-plugin-dhcp](https://github.com/sys4/netbox-plugin-dhcp) to your DHCP
servers. You maintain host reservations in NetBox, and the plugin keeps the
servers in sync.

> This project is in early development. It can read a DHCP server, but does not
> sync anything yet.
> It is an independent project and is not affiliated with NetBox Labs, sys4 or
> Technitium.

| Component                      | Status  |
|--------------------------------|---------|
| Sync engine and settings       | Done    |
| Technitium DNS Server adapter  | Done    |
| Reading reservations in NetBox | Planned |
| Background jobs and UI         | Planned |

## How it works

- Writes only the differences between NetBox and the DHCP server
- Changes only the reservations it manages, identified by a marker
- Stops if NetBox returns no reservations or too many would be deleted
- Restores the previous entry if a change fails
- Reads the scope again after writing
- Dry run by default

DHCPv4 only for now.

## Configuration

Everything is set in NetBox's `configuration.py`. See
[configuration.example.py](configuration.example.py).

| Setting          | Default                         | Meaning                                              |
|------------------|---------------------------------|------------------------------------------------------|
| `dry_run`        | `True`                          | Only report changes                                  |
| `max_deletes`    | `5`                             | Stop if one sync would delete more entries per scope |
| `allow_empty`    | `False`                         | Allow removing the last managed entry in a scope     |
| `managed_marker` | `Managed by NetBox DHCP Bridge` | Text that marks entries owned by the plugin          |
| `servers`        | `{}`                            | DHCP servers, by their name in NetBox                |

Each server has a `type`, its `scopes` and adapter-specific `options`. An option
can be read from an environment variable with `{"env": "NAME"}` or from a file
with `{"file": "/path"}`. Use this for tokens.

Check the settings and the connection. This only reads:

    python3 manage.py dhcp_bridge_check
    python3 manage.py dhcp_bridge_check -v 2    # list all, * = managed

### Technitium DNS Server

| Option    | Default  | Meaning                                                    |
|-----------|----------|------------------------------------------------------------|
| `url`     | required | Address of the web console, e.g. `https://host:53443`      |
| `token`   | required | API token                                                  |
| `verify`  | `True`   | `True`, `False` or the path to a certificate or CA bundle  |
| `timeout` | `10`     | Seconds to wait for an answer                              |

Create a separate user for the token. It needs the DhcpServer permission "View"
to read and "Modify" to write. The comment of a reservation holds the marker, so
notes added there are lost when the plugin updates the entry.

Tested with version 15.6.2.

## Writing an adapter

Implement `list`, `add` and `remove` as described in
`netbox_dhcp_bridge/sync/adapters/base.py`. `memory.py` is a minimal example.
Adapters can live in their own package and are found through the
`netbox_dhcp_bridge.adapters` entry point group.

## Development

The sync engine runs without NetBox:

    pip install -e ".[dev]"
    pytest
    ruff check .

## License

MIT
