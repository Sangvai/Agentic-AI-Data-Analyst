# Interview guide

## Explain the project in 30 seconds

“I built a local analytics app that turns questions about uploads into SQL and explains the result. FastAPI ingests the data and creates a separate SQLite snapshot for each upload. The LangGraph workflow retrieves the schema, asks a configurable model for an analysis plan, validates the plan, executes the compiled SQL, and renders the result for Streamlit. I built a direct question-to-SQL baseline to measure the effect of the workflow.”

## Why LangGraph?

The application contains a genuine branch and a bounded loop. An ambiguous request exits early with a clarification question. A missing field, inflated join, query failure, or invalid result can send feedback to the planner for one retry. A typed state tracks the plan, compiled SQL, attempt count, validation findings and response across nodes. The actual SQL generation and validation are ordinary Python functions you can test independently.

## Explain the two kinds of validation

SQLite's read-only mode, authorizer and time or result limits govern what a query is allowed to do. The analytical checks govern what a query measures. For the Berka failure case, the audit counted base and joined rows before aggregation. The wrong join increased 682 loan rows to 5,434. The replay provider revised to a unique account lookup, and the new result matched the reference counts.

A ratio uses paired observations so a missing numerator does not leave its denominator in the calculation. Division by a zero denominator returns SQL NULL. The result check verifies expected columns, one row per group and finite numeric values. Rankings return all ties.

## What can still go wrong?

“Revenue” could refer to gross sales or net sales after refunds. If a planner picks the gross-sales column and both columns are valid, the SQL can pass every structural check while answering the wrong business question. An explicit metric definition or clarification helps resolve that. Candidate key uniqueness also cannot establish that two similarly named IDs represent the same entity.

## What can I claim about the benchmark?

“I ran 36 scripted cases across Berka bank data, Philadelphia Fed credit-card trends, and synthetic retail sales. The replay produced 30 correct direct outcomes and 36 correct validated outcomes. It verifies the tested safeguards on known failure modes. I need the live same-model run to estimate whether validation improves model answer accuracy on these questions.” See [the evaluation report](EVALUATION.md) for the actual action counts and timings.

