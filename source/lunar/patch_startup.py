"""Fingerprint-bound edits to Lunar's shared bootstrap HTTP downloader."""
import base64
import difflib
import hashlib
import struct

GENESIS_SHA256 = '5b44a8fd885c6d901a42c58337ca93bb72e944d979fcc3a54c12d2d3564ec1f0'
GENESIS_SHA1 = '382f8aafb9fa2bdff92a83d7b02d13b950ab726c'
PATCHED_GENESIS_SHA1 = '12ec07a090a9d071363d1884a958682cd00c7d91'
ORIGIN_HELPER = 'local/lunar/BootstrapDownloads'
HTTP_ENTRY = 'com/moonsworth/lunar/g/f/e.class'
HTTP_SHA256 = '074447dd3d03f13daeb0d4486be4c8924e415261c07cd3cc566314e63725c72f'


def patch_http(data, class_file):
    if hashlib.sha256(data).hexdigest() != HTTP_SHA256:
        raise ValueError('Unsupported bootstrap HTTP class')
    cf = class_file(data)
    sends = []
    for index, entry in enumerate(cf.cp):
        if entry and entry[0] == 10:
            owner, nt = struct.unpack_from('>HH', entry, 1)
            owner_name = cf.utf(struct.unpack_from('>H', cf.cp[owner], 1)[0])
            name, descriptor = struct.unpack_from('>HH', cf.cp[nt], 1)
            if (owner_name, cf.utf(name), cf.utf(descriptor)) == (
                    'java/net/http/HttpClient', 'send',
                    '(Ljava/net/http/HttpRequest;Ljava/net/http/HttpResponse$BodyHandler;)Ljava/net/http/HttpResponse;'):
                sends.append(index)
    if len(sends) != 1:
        raise ValueError('Unsupported bootstrap HTTP send reference')
    owner = cf.add(b'\x07' + struct.pack('>H', cf.utf_add(ORIGIN_HELPER)))
    nt = cf.add(b'\x0c' + struct.pack('>HH', cf.utf_add('send'), cf.utf_add(
        '(Ljava/net/http/HttpClient;Ljava/net/http/HttpRequest;Ljava/net/http/HttpResponse$BodyHandler;)Ljava/net/http/HttpResponse;')))
    send_ref = cf.add(b'\x0a' + struct.pack('>HH', owner, nt))
    found = set()
    for kind, name, descriptor, attrs in cf.members:
        if kind != 'method':
            continue
        for start, end, attr, index in attrs:
            if attr != 'Code':
                continue
            stack, locals_count, size = struct.unpack_from('>HHI', cf.tail, start + 6)
            offset = start + 14
            code = bytes(cf.tail[offset:offset + size])
            if descriptor == '(Ljava/util/List;Ljava/lang/String;Ljava/util/function/Predicate;)V':
                if code.count(b'\x10\x07\xa4') != 2:
                    raise ValueError('Unsupported repository retry loops')
                call = b'\xb6' + struct.pack('>H', sends[0])
                if code.count(call) != 1:
                    raise ValueError('Unsupported Maven HTTP send call')
                # Each existing do/while executes once; bytecode offsets and frames stay valid.
                code = code.replace(b'\x10\x07\xa4', b'\x02\x00\xa4')
                # Same stack effect and instruction length; retain exception tables/frames.
                cf.tail[offset:offset + size] = code.replace(call, b'\xb8' + struct.pack('>H', send_ref))
                found.add('retries')
            elif name == '<clinit>':
                # ldc2_w long, Duration.ofMillis, putstatic connect; ...; getstatic connect, putstatic request
                if (len(code) < 28 or code[0] != 0x14 or code[3] != 0xb8 or code[6] != 0xb3
                        or code[9] != 0xb2 or code[10:12] != code[7:9] or code[12] != 0xb3):
                    raise ValueError('Unsupported HTTP client initialization')
                connect, request = code[7:9], code[13:15]
                long_index = len(cf.cp)
                cf.cp.extend([b'\x05' + struct.pack('>q', 15000), None])
                # Request timeout keeps the original 180s; only opening a connection is limited to 15s.
                code = (code[:6] + b'\xb3' + request + b'\x14' + struct.pack('>H', long_index)
                        + b'\xb8' + code[4:6] + b'\xb3' + connect + code[15:])
                clinit = (code, stack, locals_count)
                found.add('connect')
    if found != {'retries', 'connect'}:
        raise ValueError('Bootstrap download methods missing')
    changed = cf.replace_methods({('<clinit>', '()V'): clinit})
    edits = [dict(offset=a, length=b-a, dataBase64=base64.b64encode(changed[c:d]).decode('ascii'))
             for tag, a, b, c, d in difflib.SequenceMatcher(None, data, changed, autojunk=False).get_opcodes()
             if tag != 'equal']
    check = bytearray(data)
    for edit in reversed(edits):
        check[edit['offset']:edit['offset'] + edit['length']] = base64.b64decode(edit['dataBase64'])
    if check != changed or len(edits) > 24:
        raise ValueError('Bootstrap splice verification failed')
    return changed, edits
