-- More than one LLM judge: each is named llm:<vendor> and keeps its own grade, so
-- both can be checked against the human labels. The grades so far came from OpenAI.
ALTER TABLE search.relevance_label DROP CONSTRAINT relevance_label_judge_check;
UPDATE search.relevance_label SET judge = 'llm:openai' WHERE judge = 'llm';
ALTER TABLE search.relevance_label
    ADD CONSTRAINT relevance_label_judge_check
    CHECK (judge IN ('rule', 'human') OR judge LIKE 'llm:%');
