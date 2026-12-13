import sys
from unittest.mock import patch

import pytest

from cidd.cli import main
from cidd.contracts.expander import REPOSITORY_RESPONSE_SCHEMA
from cidd.providers.ollama import OllamaProvider


@pytest.mark.parametrize('name', ['ollama', 'meta'])
def test_build_graph_provider_protocol(monkeypatch, tmp_path, name):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, 'argv', ['cidd', 'build-graph', '--provider', name])
    with patch('cidd.cli.load_genome', return_value={}), patch('cidd.cli.validate_genome'), patch('cidd.cli.create_provider') as provider, patch('cidd.cli.expand_repository_contracts', return_value=({}, [])), patch('cidd.cli.build_graph'), patch('cidd.cli.write_graph'):
        main()
    options = provider.call_args.kwargs
    if name == 'ollama':
        assert options['response_schema'] == REPOSITORY_RESPONSE_SCHEMA
    else:
        assert 'response_schema' not in options


def test_repository_schema_sent_to_native_ollama():
    provider = OllamaProvider(response_schema=REPOSITORY_RESPONSE_SCHEMA)
    with patch.object(provider, '_post', return_value={'message': {'content': '{"interface":"example"}'}}) as post:
        provider.generate('system', 'user')
    assert post.call_args.args[1]['format'] == REPOSITORY_RESPONSE_SCHEMA
    assert REPOSITORY_RESPONSE_SCHEMA['required'] == ['interface']
