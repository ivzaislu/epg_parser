"""Decode complete HTML entity references in plain text, exactly once."""
import re
from html import unescape
from html.entities import html5

ENTITY = re.compile(r'&(?:#[0-9]+|#[xX][0-9a-fA-F]+|[A-Za-z][A-Za-z0-9]*);')

def decode_entities(value):
    def decode(match):
        token = match.group()
        if token.startswith('&#'):
            try:
                decoded = unescape(token)
            except (ValueError, OverflowError):
                return token
        else:
            decoded = html5.get(token[1:], token)
        # Keep XML 1.0-invalid decoded characters out of exported text.
        if any(not (ord(c) in (9,10,13) or 32<=ord(c)<=0xD7FF or
                    0xE000<=ord(c)<=0xFFFD or 0x10000<=ord(c)<=0x10FFFF)
               for c in decoded):
            return token
        return decoded
    return ENTITY.sub(decode,value)
