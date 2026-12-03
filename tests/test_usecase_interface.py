import pytest
from cidd.contracts.materializer import derive_use_case_interface
from cidd.genome.parser import GenomeError


def test_create_todo_public_interface():
    result = derive_use_case_interface(
        {'name': 'CreateTodo', 'input': {'title': 'string'}, 'output': 'Todo',
         'depends_on': ['domain.Todo', 'domain.TodoRepository']},
        'dart', {'Todo'}, {'domain.TodoRepository'})
    assert 'CreateTodo(TodoRepository repository)' in result
    assert 'Todo execute(String title);' in result


def test_list_todos_public_interface():
    result = derive_use_case_interface(
        {'name': 'ListTodos', 'input': {}, 'output': 'list<Todo>',
         'depends_on': ['domain.TodoRepository']},
        'dart', {'Todo'}, {'domain.TodoRepository'})
    assert 'List<Todo> execute();' in result


def test_reject_unknown_type():
    with pytest.raises(GenomeError):
        derive_use_case_interface({'name': 'Broken', 'input': {}, 'output': 'Magic'},
                                  'dart', {'Todo'}, {'domain.TodoRepository'})

def test_use_case_requires_concrete_class():
    result = derive_use_case_interface(
        {
            "name": "CreateTodo",
            "input": {"title": "string"},
            "output": "Todo",
            "depends_on": [
                "domain.Todo",
                "domain.TodoRepository",
            ],
        },
        "dart",
        {"Todo"},
        {"domain.TodoRepository"},
    )

    assert "class CreateTodo {" in result
    assert "abstract" not in result
    assert "interface class" not in result
    assert "  CreateTodo(TodoRepository repository);" in result
    assert "  Todo execute(String title);" in result


def test_async_use_case_public_api():
    result = derive_use_case_interface(
        {
            "name": "AcceptRide",
            "input": {
                "rideId": "int",
                "driverId": "int",
            },
            "output": "Ride",
            "depends_on": [
                "domain.Ride",
                "domain.RideRepository",
            ],
        },
        "dart",
        {"Ride"},
        {"domain.RideRepository"},
        asynchronous=True,
    )

    assert "class AcceptRide {" in result
    assert "abstract" not in result
    assert "  AcceptRide(RideRepository repository);" in result
    assert "Future<Ride> execute(int rideId, int driverId);" in result
