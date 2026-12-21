"""
Evaluation harness for the personal voice assistant.

Three layers (see evals/README.md):
  - tools  : plain tests of the booking tools, no LLM (tests/evals/test_tool_layer.py)
  - text   : scripted caller turns driven straight through the LangGraph agent
  - audio  : synthetic speech sent through POST /api/converse, timed over SSE

Run `python -m evals --help` for the CLI.
"""

__all__ = ["__version__"]

__version__ = "0.1.0"
