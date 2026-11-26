from pathlib import Path
from typing import TypedDict

from .planning import AnalysisPlan, PlanError, compile_plan, validate_result
from .profile import context
from .providers import Provider, ProviderError
from .sqlite_tools import QueryError, query
from .visuals import chart_for, summarize

UNCERTAINTY = "Checks verify SQL against the proposed plan and data profile. The plan may still misinterpret the question or business definition."


class State(TypedDict, total=False):
    path: Path
    profile: dict
    question: str
    confirmed: list[list[str]]
    schema: dict
    plan: AnalysisPlan
    compiled: dict
    table: dict
    attempts: int
    feedback: str
    audit: list[str]
    response: dict


def disposition(reply):
    action = reply.get("action")
    if action == "answer":
        return None
    if action not in ("clarify", "unanswerable") or not isinstance(reply.get("message"), str):
        raise PlanError("Provider response is missing a valid action or message.")
    return {"status": action, "message": reply["message"][:800]}


def payload_for(profile, question, confirmed):
    schema = context(profile)
    schema["links"] = [*schema["links"], *confirmed]
    return {"question": question, "schema": schema}


def _nodes(provider, with_chart):
    def retrieve(state):
        data = payload_for(state["profile"], state["question"], state["confirmed"])
        return {"schema": data["schema"], "attempts": 0, "audit": [], "feedback": "", "response": {}}

    def retry(state, error):
        return {"feedback": str(error), "audit": [*state["audit"], str(error)]}

    def interpret(state):
        attempts = state["attempts"] + 1
        payload = {"question": state["question"], "schema": state["schema"]}
        if state["feedback"]:
            payload["validation_feedback"] = state["feedback"]
        clean = {"attempts": attempts, "feedback": "", "response": {}}
        try:
            reply = provider.ask("plan", payload)
            action = disposition(reply)
            if action is not None:
                return {**clean, "response": action}
            return {**clean, "plan": reply.get("plan")}
        except PlanError as exc:
            return {**clean, **retry(state, exc)}
        except ProviderError as exc:
            return {**clean, "response": {"status": "provider_error", "message": str(exc)}}

    def generate(state):
        try:
            return {"compiled": compile_plan(state["path"], state["schema"], state["plan"])}
        except (PlanError, QueryError, OverflowError) as exc:
            return retry(state, exc)

    def execute(state):
        statement = state["compiled"]
        try:
            return {"table": query(state["path"], state["schema"]["tables"], statement["sql"], statement["params"])}
        except QueryError as exc:
            return retry(state, exc)

    def verify(state):
        try:
            checks = validate_result(state["compiled"], state["table"])
        except PlanError as exc:
            return retry(state, exc)
        return {"compiled": {**state["compiled"], "checks": checks}}

    def render(state):
        c, table = state["compiled"], state["table"]
        message = summarize(table)
        if c["applied"]["ranking"] and table["rows"]:
            message = " · ".join(f"{label if label is not None else '(missing)'}: {value:,}" for label, value in table["rows"])
        return {"response": {"status": "answer", "message": message, "sql": c["sql"], "parameters": c["params"],
                             "result": table, "chart": chart_for(table, c["applied"]["group"]) if with_chart else None,
                             "applied": c["applied"], "checks": ["SQLite read-only authorization and query limits applied.", *c["checks"]],
                             "uncertainty": UNCERTAINTY}}

    def stop(state):
        return {"response": {"status": "validation_error", "message": state["feedback"]}}

    return {"retrieve": retrieve, "interpret": interpret, "generate": generate, "execute": execute,
            "verify": verify, "render": render, "stop": stop}


def _route(state, otherwise):
    if state["response"]:
        return "done"
    if state["feedback"]:
        return "interpret" if state["attempts"] < 2 else "stop"
    return otherwise


def build_graph(provider, with_chart=True):
    from langgraph.graph import END, START, StateGraph

    graph = StateGraph(State)
    for name, node in _nodes(provider, with_chart).items():
        graph.add_node(name, node)
    graph.add_edge(START, "retrieve")
    graph.add_edge("retrieve", "interpret")
    for name, next_node in zip(("interpret", "generate", "execute", "verify"),
                               ("generate", "execute", "verify", "render"), strict=True):
        graph.add_conditional_edges(
            name, lambda state, target=next_node: _route(state, target),
            {"done": END, "interpret": "interpret", "stop": "stop", next_node: next_node},
        )
    graph.add_edge("render", END)
    graph.add_edge("stop", END)
    return graph.compile()


def run_workflow(provider: Provider, path, profile, question, confirmed=(), *, with_chart=True, engine="langgraph"):
    initial: State = {"path": path, "profile": profile, "question": question, "confirmed": list(confirmed)}
    if engine == "langgraph":
        state = build_graph(provider, with_chart).invoke(initial)
    elif engine == "nodes":
        # Diagnostic mode for the benchmark and core tests on stdlib-only runtimes.
        nodes = _nodes(provider, with_chart)
        order = {"interpret": "generate", "generate": "execute", "execute": "verify", "verify": "render"}
        state = {**initial, **nodes["retrieve"](initial)}
        current = "interpret"
        while current != "done":
            state.update(nodes[current](state))
            current = _route(state, order.get(current, "done"))
    else:
        raise ValueError("Unknown execution engine.")
    return {**state["response"], "attempts": state["attempts"], "validation_feedback": state["audit"]}


def run_baseline(provider: Provider, path, profile, question, confirmed=(), *, with_chart=False):
    response = {"attempts": 1, "validation_feedback": []}
    try:
        reply = provider.ask("direct", payload_for(profile, question, confirmed))
        action = disposition(reply)
        if action is not None:
            return {**response, **action}
        sql = reply.get("sql")
        result = query(path, profile["tables"], sql)
        return {**response, "status": "answer", "sql": sql, "result": result, "message": summarize(result),
                "chart": chart_for(result) if with_chart else None,
                "checks": ["SQLite read-only authorization and query limits applied."]}
    except ProviderError as exc:
        return {**response, "status": "provider_error", "message": str(exc)}
    except (PlanError, QueryError) as exc:
        return {**response, "status": "query_error", "message": str(exc)}

