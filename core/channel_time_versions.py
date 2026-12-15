"""Declared broadcast variants are labels, not timezone conversion rules."""
import re
import unicodedata


def shift(value):
    value=unicodedata.normalize('NFKC',value or '').casefold()
    # Do not interpret channel numbers (Россия-24), age suffixes (16+)
    # or unmarked geographical names as a numerical broadcast offset.
    matches=re.findall(r'\+\s*(\d{1,2})(?!\d)|(?:^|[\s(])[-−]\s*(\d{1,2})(?!\d)',value)
    return tuple(sorted({int(a) if a else -int(b) for a,b in matches}))


def compatible(members):
    labels={shift(m.get('name','')) for m in members}
    return len(labels)<=1 and not any(len(v)>1 for v in labels)


def variant_key(value):
    """Normalize presentation around a single terminal signed label only.

    Keep the signed number in the key; never match a base feed to a
    declared shifted feed by removing that number.
    """
    value=re.sub(r'\s*[\[(]?\s*([+−-])\s*(\d{1,2})\s*[\])]?$',
                 lambda m:' '+m[1].replace('−','-')+str(int(m[2])),value) if shift(value) else value
    return value.strip()
