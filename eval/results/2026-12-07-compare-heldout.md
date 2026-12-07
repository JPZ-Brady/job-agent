# Extraction accuracy: before vs after vs sonnet (heldout set)

10 pages, the same in every run. Gold answers drafted by Claude from the saved pages; not checked line by line by a person.
None of these pages existed while the prompts were written, so this is a held-out test.

| Field | before (claude-haiku-5-5, v1) | after (claude-haiku-5-5, v2) | sonnet (claude-sonnet-5-5, v2) |
|---|---|---|---|
| title | 100% | 100% | 100% |
| company | 100% | 100% | 100% |
| location | 70% | 90% | 80% |
| deadline | 90% | 100% | 90% |
| visa_sponsorship | 70% | 100% | 100% |
| salary | 100% | 90% | 90% |
| must_have | F1 0.75 | F1 0.74 | F1 0.75 |
| nice_to_have | F1 0.67 | F1 0.73 | F1 0.48 |
| cost of the whole run | $0.0074 (15 calls) | $0.0083 (15 calls) | $0.1636 (15 calls) |
