# Changelog

## 1.0.0rc3

- The automatic sync recovers by itself if a run dies, for example because the server
  ran out of memory. Before, it stopped until the dead job was removed by hand.
- README: memory requirements

## 1.0.0rc2

- Adapters for Pi-hole 6 and for OPNsense (Dnsmasq and Kea). Both are untested on
  real installations.
- Adapters can implement `commit` and `close`

## 1.0.0rc1

First release candidate.

- Sync host reservations from netbox-plugin-dhcp to Technitium DNS Server
- Take over existing reservations with `--adopt`
- Limits on deletions, rollback of failed changes and a check after writing
- Automatic sync by interval and after changes in NetBox
- Notification when an automatic sync fails and when it works again
- Adapter interface for further DHCP servers
