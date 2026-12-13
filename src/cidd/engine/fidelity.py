"""Narrow, deterministic fidelity check for literal Flutter AppBar titles.

Not a Dart parser or a proof of runtime behavior. Dynamic titles, aliases,
interpolation and indirect widget construction are deliberately unsupported.
"""
import json
import re


class ContractFidelityError(ValueError):
    def __init__(self, expected: str):
        self.expected = expected
        super().__init__('screen.title must be rendered exactly as ' + json.dumps(expected, ensure_ascii=False))


_TOKEN = re.compile(r'''\s+|//[^\n]*|/\*|(?:[rR])?(?:\x27\x27\x27[\s\S]*?\x27\x27\x27|"""[\s\S]*?"""|\x27(?:\\[\s\S]|[^\x27\\\r\n])*\x27|"(?:\\[\s\S]|[^"\\\r\n])*")|[A-Za-z_$][\w$]*|[^\s]''')


def _tokens(source):
    pos = 0
    while pos < len(source):
        match = _TOKEN.match(source, pos)
        if match is None:
            return
        token = match.group()
        pos = match.end()
        if token == '/*':
            depth = 1
            while depth and pos < len(source):
                if source.startswith('/*', pos):
                    depth += 1
                    pos += 2
                elif source.startswith('*/', pos):
                    depth -= 1
                    pos += 2
                else:
                    pos += 1
            if depth:
                return
        elif not token.isspace() and not token.startswith('//'):
            yield token


def _literal(token):
    raw = token.startswith(('r\'', 'r"'))
    if raw:
        token = token[1:]
    if len(token) < 2 or token[0] not in "\"'" or token[-1] != token[0]:
        return None
    if token.startswith(token[0] * 3):
        return None
    text = token[1:-1]
    if raw:
        return text
    # Decode only ordinary literal escapes; reject interpolation and unknown escapes.
    result = []
    escapes = {'n':'\n', 'r':'\r', 't':'\t', '\\':'\\', "'":"'", '"':'"', '$':'$'}
    pos = 0
    while pos < len(text):
        ch = text[pos]
        pos += 1
        if ch == '$':
            return None
        if ch == '\\':
            if pos >= len(text) or text[pos] not in escapes:
                return None
            ch = escapes[text[pos]]
            pos += 1
        result.append(ch)
    return ''.join(result)


def _titles(tokens):
    for i in range(len(tokens)-1):
        if tokens[i:i+2] != ['AppBar', '(']:
            continue
        depth = 1
        j = i + 2
        found = None
        while j < len(tokens) and depth:
            if depth == 1 and tokens[j:j+2] == ['title', ':']:
                k = j + 2
                if tokens[k:k+1] == ['const']:
                    k += 1
                if tokens[k:k+2] == ['Text', '('] and k+3 < len(tokens) and tokens[k+3] in (')', ','):
                    end = k + 2
                    text_depth = 1
                    while end + 1 < len(tokens) and text_depth:
                        end += 1
                        if tokens[end] in ('(', '[', '{'):
                            text_depth += 1
                        elif tokens[end] in (')', ']', '}'):
                            text_depth -= 1
                    if text_depth == 0 and tokens[end+1:end+2] in ([','], [')']):
                        found = _literal(tokens[k+2])
            if tokens[j] in ('(', '[', '{'):
                depth += 1
            elif tokens[j] in (')', ']', '}'):
                depth -= 1
            j += 1
        yield found


def validate_fidelity(contract, source: str) -> None:
    if contract.language.lower() != 'dart' or not contract.contract_id.startswith('presentation.'):
        return
    try:
        spec = json.loads(contract.specification)
    except (TypeError, ValueError):
        return  # Legacy free-text specifications have no structured title.
    expected = spec.get('title') if isinstance(spec, dict) else None
    if not isinstance(expected, str) or not expected:
        return
    titles = list(_titles(list(_tokens(source))))
    if not titles or any(title != expected for title in titles):
        raise ContractFidelityError(expected)
