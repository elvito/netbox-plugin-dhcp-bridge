# NetBox DHCP Bridge

NetBox DHCP Bridge connects
[netbox-plugin-dhcp](https://github.com/sys4/netbox-plugin-dhcp) to your DHCP
servers. You maintain host reservations in NetBox, and the plugin keeps the
servers in sync.

> This project is in early development. Try it with a test scope first.
> It is an independent project and is not affiliated with NetBox Labs, sys4 or
> Technitium.

| Component                      | Status  |
|--------------------------------|---------|
| Sync engine and settings       | Done    |
| Technitium DNS Server adapter  | Done    |
| Reading reservations in NetBox | Done    |
| Sync command                   | Done    |
| Automatic sync                 | Done    |
| UI                             | Planned |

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
| `interval`       | `0`                             | Minutes between automatic syncs, `0` for off         |
| `sync_on_change` | `False`                         | Sync shortly after a change in NetBox                |
| `servers`        | `{}`                            | DHCP servers, by their name in NetBox                |

Each server has a `type`, its `scopes` and adapter-specific `options`. An option
can be read from an environment variable with `{"env": "NAME"}` or from a file
with `{"file": "/path"}`. Use this for tokens.

Check the settings and the connection. This only reads:

    python3 manage.py dhcp_bridge_check
    python3 manage.py dhcp_bridge_check -v 2    # list all, * = managed

## Syncing

    python3 manage.py dhcp_bridge_sync            # show what would change
    python3 manage.py dhcp_bridge_sync --apply    # change it

`--apply` also needs `"dry_run": False` in the settings. `-v 2` lists more
details, `--server NAME` limits the run to one server.

The plugin reads the host reservations of `netbox-plugin-dhcp` that belong to a
DHCP server directly or through its subnets. A reservation needs an IPv4 address
and a hardware address. If one is missing, it is skipped and reported, and its
entry on the DHCP server stays.

If you removed many reservations on purpose, raise the limit for one run with
`--max-deletes N`.

### Automatic sync

Set `interval` and `sync_on_change`, then restart `netbox` and `netbox-rq`. Runs
appear under Operations > Jobs with their log. They follow the same rules as
`--apply`: servers with `dry_run` on are only checked, and unmanaged entries are
never adopted.

Use both settings together. A change in NetBox starts a sync a few seconds later,
and the interval catches changes that were missed.

### Existing reservations

Entries without the marker are never changed. If NetBox has exactly the same
reservation, the entry can be taken over:

    python3 manage.py dhcp_bridge_sync --adopt            # show
    python3 manage.py dhcp_bridge_sync --adopt --apply    # take over

This removes and adds each entry once to set the marker. An existing comment is
replaced. If the entry differs from NetBox, it is reported as a conflict and you
have to correct one side.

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

If "DNS updates" is enabled for the scope, Technitium deletes the A and PTR
records of a host when its reservation is removed and creates new ones when it
is added. This also affects records written by other tools, and it happens with
every update and adoption. Disable the option if NetBox provides your DNS
records.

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

The tests in `tests_netbox` need a NetBox installation with both plugins:

    cd /opt/netbox/netbox
    PYTHONPATH=/path/to/this/repository python3 manage.py test tests_netbox

Set `TECHNITIUM_URL` to run `tests/test_technitium.py` against a real server.
See the file for details.

## License

MIT
