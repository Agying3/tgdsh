"""Split Telegram HTML without breaking entities or leaving tags unbalanced."""
import re


def chunks(text, limit):
    opened, parts, current = [], [], ''
    for token in re.findall(r'<[^>]+>|&(?:#\d+|#x[\da-fA-F]+|\w+);|[^<&]|[<&]', text):
        tag = re.fullmatch(r'<(/?)(\w+)[^>]*>', token)
        next_open = list(opened)
        if tag:
            if tag[1]:
                if next_open and next_open[-1][0] == tag[2]:
                    next_open.pop()
            else:
                next_open.append((tag[2], token))
        suffix = ''.join(f'</{name}>' for name, _ in reversed(next_open))
        if len(current) + len(token) + len(suffix) > limit:
            parts.append(current + ''.join(f'</{name}>' for name, _ in reversed(opened)))
            current = ''.join(raw for _, raw in opened)
            if len(current) + len(token) + len(suffix) > limit:
                raise ValueError('single HTML entity or nesting exceeds Telegram message limit')
        current += token
        opened = next_open
    if current:
        parts.append(current + ''.join(f'</{name}>' for name, _ in reversed(opened)))
    return parts
