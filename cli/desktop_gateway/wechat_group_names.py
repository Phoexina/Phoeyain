"""Read member display names from the WeChat room metadata blob."""

from messaging.protocol import display_name


def _varint(data, offset):
    value = 0
    for shift in range(0, 70, 7):
        if offset == len(data):
            break
        byte = data[offset]
        offset += 1
        value |= (byte & 127) << shift
        if byte < 128:
            return value, offset
    raise ValueError('Invalid room metadata varint')


def _fields(data):
    offset = 0
    while offset < len(data):
        tag, offset = _varint(data, offset)
        number, wire = divmod(tag, 8)
        if not number:
            raise ValueError('Invalid room metadata field')
        if wire == 0:
            _, offset = _varint(data, offset)
            continue
        if wire == 2:
            length, offset = _varint(data, offset)
        elif wire in (1, 5):
            length = 8 if wire == 1 else 4
        else:
            raise ValueError('Unsupported room metadata field')
        end = offset + length
        if end > len(data):
            raise ValueError('Truncated room metadata')
        if wire == 2:
            yield number, data[offset:end]
        offset = end


def group_nicknames(blob):
    if not isinstance(blob, bytes):
        return {}
    try:
        result = {}
        for number, member in _fields(blob):
            if number != 1:
                continue
            fields = {key: raw.decode('utf-8') for key, raw in _fields(member) if key in (1, 2)}
            account, nickname = fields.get(1), display_name(fields.get(2))
            if account and nickname and account != nickname:
                result[account] = nickname
        return result
    except ValueError:
        # A new WeChat schema must not interrupt delivery of readable messages.
        return {}
