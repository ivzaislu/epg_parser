"""Image URL validation. The server never downloads remote images."""
from urllib.parse import urljoin, urlsplit

def image_url(value, base=None):
    if not isinstance(value, str) or not value.strip():
        return ''
    value = value.strip()
    if len(value) > 4096 or any(ord(c) < 33 or c in '\\<>"' for c in value):
        return ''
    try:
        url = urljoin(base, value) if base else value
        parts = urlsplit(url)
        if parts.scheme != 'https' or not parts.hostname or parts.username is not None or parts.password is not None:
            return ''
        if parts.port not in (None, 443):
            return ''
        if parts.hostname.lower() == 'localhost' or '.' not in parts.hostname:
            return ''
        return parts._replace(fragment='').geturl()
    except ValueError:
        return ''
