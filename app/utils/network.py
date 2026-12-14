"""IP address helpers for the Wi-Fi check."""
import ipaddress


def _normalize(text):
    """Parse an IP address. IPv4-in-IPv6 ('::ffff:1.2.3.4') becomes plain IPv4."""
    ip = ipaddress.ip_address((text or "").strip())   # raises ValueError if invalid
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip


def parse_ip(text):
    """Return the cleaned-up text of a valid IP address, or raise ValueError."""
    return str(_normalize(text))


def _match_key(ip):
    """IPv4 must match exactly. IPv6 matches on its first 64 bits (the 'prefix'),
    because phones keep changing the second half of their IPv6 address."""
    if ip.version == 6:
        return ipaddress.ip_network(f"{ip}/64", strict=False)
    return ip


def ip_matches(client_ip, registered_ips):
    """Is this visitor's address one of the café's registered addresses?"""
    try:
        client_key = _match_key(_normalize(client_ip))
    except ValueError:
        return False
    for registered in registered_ips or []:
        try:
            if _match_key(_normalize(registered)) == client_key:
                return True
        except ValueError:
            continue    # ignore a bad saved entry instead of crashing
    return False


def ip_kind(text):
    """'public', 'private', 'loopback' or 'invalid' (for the settings page)."""
    try:
        ip = _normalize(text)
    except ValueError:
        return "invalid"
    if ip.is_loopback:
        return "loopback"
    if ip.is_global:
        return "public"
    return "private"