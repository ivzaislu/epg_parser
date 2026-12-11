"""Read bounded HTTP bodies without unbounded decompression."""
import zlib

def read_body(response,limit):
    encoding=response.headers.get('content-encoding','identity').strip().lower() or 'identity'
    if encoding not in ('identity','gzip','deflate'):
        raise ValueError(f'Unsupported Content-Encoding: {encoding[:80]}')
    out=bytearray()
    if encoding=='identity':
        for chunk in response.iter_bytes(chunk_size=65536):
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
