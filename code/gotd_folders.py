"""Read explicit group membership in gotd/cli v0.12.1, including shared folders."""
import json
import re


def parse_directory(output):
    # @ADR-0007 CLI JSON omits dialogFilterChatlist. Read only the folder response
    # in memory and require the normal completed JSON envelope as a trailer.
    trace, sep, tail = output.replace('\r\n', '\n').rpartition('\n{')
    if not sep or ' messages.dialogFilters\n' not in trace:
        raise ValueError('missing folder response')
    envelope = json.loads('{' + tail)
    if envelope.get('schema') != 1 or not isinstance(envelope['data']['folders'], (list, type(None))):
        raise ValueError('unrecognized folder response')
    body = trace.rsplit(' messages.dialogFilters\n', 1)[1]
    sections = re.split(r'(?m)^  - (\S+)[ \t]*$', body)
    if len(sections) < 3 or sections[0].strip() != 'filters:':
        raise ValueError('incomplete filters')
    folders, seen = [], set()
    for kind, block in zip(sections[1::2], sections[2::2]):
        if kind == 'dialogFilterDefault':
            continue
        if kind not in ('dialogFilter', 'dialogFilterChatlist'):
            raise ValueError('unsupported filter')
        ids = re.findall(r'(?m)^      id: ([1-9]\d*)$', block)
        titles = re.findall(r'(?m)^      title: textWithEntities\n        text: (.+)$', block)
        if len(ids) != 1 or len(titles) != 1 or ids[0] in seen:
            raise ValueError('invalid folder identity')
        seen.add(ids[0])
        # Dynamic Telegram filters cannot be reconstructed from explicit peers.
        if re.search(r'(?m)^      (?:groups|broadcasts|contacts|non_contacts|bots|exclude_\w+): true$', block):
            continue
        parts = re.split(r'(?m)^      (\w+_peers):[ \t]*$', block)
        expected = ['pinned_peers', 'include_peers']
        if kind == 'dialogFilter':
            expected.append('exclude_peers')
        if parts[1::2] != expected:
            raise ValueError('incomplete peer lists')
        members = set()
        for field, entries in zip(parts[1::2], parts[2::2]):
            peers = re.split(r'(?m)^      - (\S+)[ \t]*$', entries)
            if peers[0].strip():
                raise ValueError('malformed peer list')
            for tag, detail in zip(peers[1::2], peers[2::2]):
                if tag in ('inputPeerUser', 'inputPeerSelf'):
                    continue
                category = {'inputPeerChannel':'channel', 'inputPeerChat':'chat'}.get(tag)
                if not category:
                    raise ValueError('unknown peer type')
                values = re.findall(r'(?m)^          ' + category + r'_id: ([1-9]\d*)$', detail)
                if len(values) != 1:
                    raise ValueError('missing group id')
                key = (category, values[0])
                if field == 'exclude_peers':
                    members.discard(key)
                else:
                    members.add(key)
        folders.append(dict(id=int(ids[0]), title=titles[0], explicit=True,
                            members=[dict(type=k, id=v) for k,v in sorted(members)]))
    return folders
