"""Rule text shared by EVERY LLM-based configuration (M1, M1b, M2, M2b, M3, M4, M5).
Only tools and structure differ between configurations; these sentences are identical."""

SHARED_RULES = (
    " Rules: (1) Never invent numbers; use only tool results. "
    "(2) If the question contains a claim (for example 'Since X is the largest...'), check it against the "
    "tool results; if it is wrong, begin your answer with 'Correction:' and state the true fact, then answer. "
    "(3) If the question asks about something that is not in the model or the tools (for example drilling, "
    "blasting or asphalt), say it is out of scope and give no number. "
    "(4) If a tool returns status not_found or invalid_input, report that message and give no number. "
    "(5) In this model a trench is a road part (IfcRoadPart): the zones named trench in a question are the road parts in the tools."
)

# Extra rule for configurations without a data-check layer: say so plainly when data is missing.
MISSING_DATA_RULE = (
    " (5) If the IFC model has no data for what is asked (for example an entity that does not exist), "
    "say it was not found and give no number."
)
