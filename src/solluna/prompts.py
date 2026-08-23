import json, re
from pathlib import Path
from jsonschema import validate
ROOT=Path(__file__).resolve().parent
def _render(name, **kw):
    text=(ROOT/"templates"/name).read_text(encoding="utf-8")
    for k,v in kw.items(): text=text.replace("{{"+k+"}}",str(v))
    return text.replace("\r\n","\n").strip()+"\n"
def render_luna_prompt(**kw): return _render("luna.md",**kw)
def render_sol_size_prompt(**kw): return _render("sol-size.md",**kw)
def render_sol_review_prompt(**kw): return _render("sol-review.md",**kw)
def _validate(value,name):
    schema=json.loads((ROOT/"schemas"/name).read_text(encoding="utf-8")); validate(value,schema); return value
def validate_luna_result(value): return _validate(value,"luna-result.schema.json")
def validate_sol_decision(value):
    value=_validate(value,"sol-decision.schema.json"); verdict=value["verdict"]
    if verdict in ("RUN","REVISE") and not value.get("next_handoff_markdown"): raise ValueError("handoff required")
    if verdict in ("BLOCKED","COMPLETE") and value.get("next_handoff_markdown"): raise ValueError("handoff forbidden")
    return value
