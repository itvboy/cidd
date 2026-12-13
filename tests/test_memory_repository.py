import json
from copy import deepcopy
from pathlib import Path
import pytest
import yaml
from cidd.contracts.expander import expand_repository_contracts
from cidd.contracts.materializer import build_graph
from cidd.engine.bootstrap import bootstrap_flutter
from cidd.engine.assembly import _prepare_dependencies
from cidd.genome.parser import GenomeError
from cidd.providers.base import LLMResponse

GENOME = '''genome: '0.1'
project:
  name: cidd_flutter_lab
  template: flutter
  language: dart
  description: Simple in-memory counter.
domain:
  entities:
  - name: Counter
    description: Immutable counter value, initially zero.
    fields:
    - name: value
      type: int
      default: 0
application:
  use_cases:
  - name: GetCounter
    input: {}
    output: Counter
    description: Return current counter from the repository.
    rules: [Return the current counter without changing it.]
  - name: IncrementCounter
    input: {}
    output: Counter
    description: Increase the counter by one and save it.
    rules: [Read current counter, Save a new Counter with value increased by one, Return the saved Counter.]
  - name: DecrementCounter
    input: {}
    output: Counter
    description: Decrease the counter by one and save it.
    rules: [Read current counter, Save a new Counter with value decreased by one, Return the saved Counter. Negative values are allowed.]
  - name: ResetCounter
    input: {}
    output: Counter
    description: Reset counter to zero and save it.
    rules: [Save Counter with value zero, Return the saved Counter.]
infrastructure:
  persistence:
  - name: MemoryCounterRepository
    provider: memory
    entity: Counter
    implements: CounterRepository
    description: Store one Counter in an instance field initialized to Counter(value: 0).
    depends_on: [domain.Counter, domain.CounterRepository]
presentation:
  framework: flutter
  entry_screen: CounterView
  screens:
  - name: CounterView
    title: CIDD Counter Lab
    description: StatefulWidget showing the current count. Load initial value using GetCounter. Plus, minus and reset buttons call the corresponding use cases synchronously and display the returned Counter.value using setState. Allow negative counts. No other state source, navigation or external packages.
    uses: [GetCounter, IncrementCounter, DecrementCounter, ResetCounter]
    widgets: [Text, ElevatedButton]
    depends_on: [application.GetCounter, application.IncrementCounter, application.DecrementCounter, application.ResetCounter, domain.Counter]
'''
# Quote the colon in the description for YAML.
GENOME = GENOME.replace('description: Store one Counter in an instance field initialized to Counter(value: 0).', 'description: "Store one Counter in an instance field initialized to Counter(value: 0)."')

class Provider:
    def generate(self, system_prompt, user_prompt):
        assert 'synchronous in-memory operations' in system_prompt
        return LLMResponse(json.dumps({'interface': 'abstract class CounterRepository {\n Counter read();\n void save(Counter counter);\n}'}))

@pytest.fixture
def genome():
    return yaml.safe_load(GENOME)

@pytest.fixture
def graph(genome):
    expanded, _ = expand_repository_contracts(genome, Provider())
    return build_graph(expanded).to_dict()

def test_memory_expansion_and_sealing(genome, graph):
    assert len(graph['contracts']) == 8
    assert len(genome['domain']['entities']) == 1
    adapter = next(c for c in graph['contracts'] if c['id'] == 'infrastructure.MemoryCounterRepository')
    assert 'MemoryCounterRepository()' in adapter['skill']
    assert 'synchronously' in adapter['skill']
    usecase = next(c for c in graph['contracts'] if c['id'] == 'presentation.CounterView')
    assert all('Future<' not in d['interface'] for d in usecase['dependencies'])

def test_mixed_providers_rejected(genome):
    adapter = deepcopy(genome['infrastructure']['persistence'][0])
    adapter['provider'] = 'http'
    genome['infrastructure']['persistence'].append(adapter)
    with pytest.raises(GenomeError, match='one provider'):
        expand_repository_contracts(genome, Provider())

@pytest.mark.parametrize('multi', [False, True])
def test_memory_bootstrap(graph, tmp_path, multi):
    if multi:
        screen = deepcopy(next(c for c in graph['contracts'] if c['id'] == 'presentation.CounterView'))
        screen['id'] = 'presentation.SecondView'
        graph['contracts'].append(screen)
    (tmp_path/'lib').mkdir()
    main = tmp_path/'lib/main.dart'
    main.write_text('class MyApp {} class MyHomePage {}')
    (tmp_path/'pubspec.yaml').write_text('name: cidd_flutter_lab\ndependencies:\n  flutter:\n    sdk: flutter\n')
    result = bootstrap_flutter(graph, tmp_path, 'cidd_flutter_lab')
    code = main.read_text()
    assert result['mode'] == 'flutter-memory'
    assert code.count('final repository = MemoryCounterRepository();') == 1
    assert 'GetCounter(repository)' in code
    assert 'sqlite3' not in code and 'TAXICAT_API_URL' not in code
    assert _prepare_dependencies(graph, tmp_path) == []
    if multi:
        assert "'/second'" in code

def test_memory_bootstrap_preserves_custom_main(graph, tmp_path):
    (tmp_path/'lib').mkdir()
    main = tmp_path/'lib/main.dart'
    main.write_text('void main() {}')
    from cidd.engine.bootstrap import BootstrapError
    with pytest.raises(BootstrapError):
        bootstrap_flutter(graph, tmp_path, 'cidd_flutter_lab')
    assert main.read_text() == 'void main() {}'
