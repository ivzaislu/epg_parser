"""Read bounded HTTP bodies without unbounded decompression."""
import re
import zlib
from core.models import StopSource

def check_cancelled(cancelled):
    if cancelled and cancelled(): raise StopSource('Collection stopped')

_CHUNK_HEADER=re.compile(rb'[0-9a-fA-F]{1,16}')
_TRAILER=re.compile(rb'[A-Za-z0-9-]{1,128}:[\x20-\x7e]*')

def _plain_robots(data):
    """Narrow compatibility for a mislabeled, already decoded robots file.
    Never accept arbitrary HTML or ignore malformed chunk framing.
    """
    try: text=data.decode('utf-8-sig')
    except UnicodeError: return False
    agents=False
    for line in text.splitlines():
        line=line.split('#',1)[0].strip()
        if not line: continue
        if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]*\s*:[^\x00-\x1f\x7f]*',line):
            return False
        key,value=line.split(':',1)
        if key.strip().lower()=='user-agent' and value.strip(): agents=True
    return agents

def _aws_chunks(response,limit,allow_plain_robots=False,cancelled=None):
    # Bound wire overhead as well as payload. Only unsigned framing is
    # supported; never try to validate or synthesize AWS signing credentials.
    wire=bytearray()
    for chunk in response.iter_raw(chunk_size=16384):
        check_cancelled(cancelled)
        if len(chunk)>limit+65536-len(wire): raise ValueError('AWS chunked response too large')
        wire.extend(chunk)
    decoded_length=response.headers.get('x-amz-decoded-content-length')
    if decoded_length is not None:
        if not re.fullmatch(r'[0-9]{1,12}',decoded_length): raise ValueError('Invalid AWS decoded length')
        decoded_length=int(decoded_length)
        if decoded_length>limit: raise ValueError('AWS decoded response too large')
    declared=response.headers.get('x-amz-trailer','')
    # Some object stores/proxies retain the content-encoding metadata after
    # decoding. Permit that case only for a complete syntactically valid
    # robots document, with no trailer declaration and no length mismatch.
    if (allow_plain_robots and not declared and len(wire)<=limit
            and (decoded_length is None or decoded_length==len(wire))
            and _plain_robots(wire)):
        return bytes(wire)
    out=bytearray(); pos=0
    while True:
        end=wire.find(b'\r\n',pos,pos+128)
        if end<0 or not _CHUNK_HEADER.fullmatch(wire[pos:end]):
            raise ValueError('Invalid or unsupported AWS chunk header')
        size=int(wire[pos:end],16); pos=end+2
        if size==0: break
        if size>limit-len(out): raise ValueError('AWS decoded response too large')
        end=pos+size
        if end+2>len(wire) or wire[end:end+2]!=b'\r\n':
            raise ValueError('Truncated or malformed AWS chunk')
        out.extend(wire[pos:end]); pos=end+2
    trailers={}
    while True:
        end=wire.find(b'\r\n',pos,pos+8192)
        if end<0: raise ValueError('Missing AWS chunk terminator')
        line=bytes(wire[pos:end]); pos=end+2
        if not line: break
        if not _TRAILER.fullmatch(line): raise ValueError('Invalid AWS trailer')
        key,value=line.split(b':',1); key=key.decode('ascii').lower()
        if key in trailers: raise ValueError('Duplicate AWS trailer')
        trailers[key]=value.strip()
    if pos!=len(wire): raise ValueError('Trailing AWS chunk data')
    if decoded_length is not None and decoded_length!=len(out): raise ValueError('AWS decoded length mismatch')
    if declared:
        expected={s.strip().lower() for s in declared.split(',')}
        if expected!=set(trailers): raise ValueError('AWS trailer mismatch')
    # Trailer syntax/length are checked, not AWS signatures or checksums.
    # This is public HTTPS content, not an authenticated S3 API client.
    return bytes(out)

def read_body(response,limit,*,allow_plain_robots=False,cancelled=None):
    encoding=response.headers.get('content-encoding','identity').strip().lower() or 'identity'
    if encoding=='aws-chunked':
        return _aws_chunks(response,limit,allow_plain_robots,cancelled)
    if encoding not in ('identity','gzip','deflate'):
        raise ValueError(f'Unsupported Content-Encoding: {encoding[:80]}')
    out=bytearray()
    if encoding=='identity':
        for chunk in response.iter_bytes(chunk_size=65536):
            check_cancelled(cancelled)
            if len(chunk)>limit-len(out): raise ValueError('Response too large')
            out.extend(chunk)
        return bytes(out)
    # gzip and RFC deflate (zlib wrapper). Limit both wire size and output.
    # Do not use HTTPX's automatic decoder for compressed bodies: a small
    # compressed chunk could expand before the caller checks its length.
    decoder=zlib.decompressobj(16+zlib.MAX_WBITS if encoding=='gzip' else zlib.MAX_WBITS)
    wire=0
    try:
        for chunk in response.iter_raw(chunk_size=16384):
            check_cancelled(cancelled)
            wire+=len(chunk)
            if wire>limit+65536: raise ValueError('Compressed response too large')
            if decoder.eof and chunk: raise ValueError('Trailing compressed data')
            data=decoder.decompress(chunk,limit-len(out)+1)
            if len(data)>limit-len(out) or decoder.unconsumed_tail:
                raise ValueError('Decompressed response too large')
            out.extend(data)
            if decoder.unused_data: raise ValueError('Trailing compressed data')
        if not decoder.eof: raise ValueError('Truncated compressed response')
    except zlib.error as exc:
        raise ValueError(f'Invalid {encoding} response') from exc
    return bytes(out)
