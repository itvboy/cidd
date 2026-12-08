from cidd.engine.feedback import route_feedback, FeedbackError
import pytest

def graph():
    return {'fingerprint':'abc','contracts':[{'id':'presentation.TodoView'},{'id':'domain.Todo'}]}

def report(stdout, status='FAIL'):
    return {'graph_fingerprint':'abc','contracts':[{'id':'presentation.TodoView','path':'lib\\presentation\\todo_view.dart','status':'ASSEMBLED'}],
            'analyzer':{'status':status,'stdout':stdout}}

def test_routes_nullable_error_to_one_contract():
    text="  error - The argument type 'int?' can't be assigned to the parameter type 'int'. - lib\\presentation\\todo_view.dart:149:38 - argument_type_not_assignable\n"
    result=route_feedback(graph(),report(text))
    assert result['affected_count']==1
    assert result['affected_contracts'][0]['id']=='presentation.TodoView'
    assert result['affected_contracts'][0]['diagnostics'][0]['code']=='argument_type_not_assignable'
    assert result['llm_calls']==0

def test_ignores_informational_lines():
    text=" info - key could be a super parameter - lib\\presentation\\todo_view.dart:12:9 - use_super_parameters\n"
    assert route_feedback(graph(),report(text,'PASS'))['affected_count']==0

def test_refuses_fingerprint_mismatch():
    bad=report(''); bad['graph_fingerprint']='other'
    with pytest.raises(FeedbackError,match='fingerprint'):route_feedback(graph(),bad)

def test_refuses_unmapped_errors():
    text='error - unknown symbol - lib\\unknown.dart:1:1 - undefined_class'
    with pytest.raises(FeedbackError,match='Unmapped'):route_feedback(graph(),report(text))

def test_multiline_message():
    text=" error - The argument type 'int?' can't be assigned to the parameter type\n         'int'. - lib\\presentation\\todo_view.dart:149:38 - argument_type_not_assignable\n"
    assert route_feedback(graph(),report(text))['affected_count']==1

def test_routes_passenger_view_error_and_ignores_warnings():
    sealed_graph = {
        "fingerprint": "abc",
        "contracts": [
            {"id": "presentation.DriverView"},
            {"id": "presentation.PassengerView"},
            {"id": "domain.Ride"},
        ],
    }

    assembly_report = {
        "graph_fingerprint": "abc",
        "contracts": [
            {
                "id": "presentation.DriverView",
                "path": "lib/presentation/driver_view.dart",
                "status": "ASSEMBLED",
            },
            {
                "id": "presentation.PassengerView",
                "path": "lib/presentation/passenger_view.dart",
                "status": "ASSEMBLED",
            },
        ],
        "analyzer": {
            "status": "FAIL",
            "stdout": (
                "warning - Unused field "
                "- lib\\presentation\\driver_view.dart:47:8 "
                "- unused_field\n"
                "error - The named parameter "
                "'backgroundColor' isn't defined. "
                "Try correcting the name\n"
                "- lib\\presentation\\passenger_view.dart:350:7 "
                "- undefined_named_parameter\n"
                "info - Deprecated member "
                "- lib\\presentation\\passenger_view.dart:531:29 "
                "- deprecated_member_use\n"
            ),
        },
    }

    result = route_feedback(
        sealed_graph,
        assembly_report,
    )

    assert result["affected_count"] == 1
    assert result["llm_calls"] == 0

    affected = result["affected_contracts"][0]

    assert affected["id"] == "presentation.PassengerView"
    assert len(affected["diagnostics"]) == 1

    diagnostic = affected["diagnostics"][0]

    assert diagnostic["code"] == "undefined_named_parameter"
    assert diagnostic["severity"] == "error"
    assert diagnostic["line"] == 350
    assert diagnostic["column"] == 7

    assert "backgroundColor" in affected["feedback"]
    assert "DriverView" not in affected["feedback"]
    assert "unused_field" not in affected["feedback"]
    assert "deprecated_member_use" not in affected["feedback"]
