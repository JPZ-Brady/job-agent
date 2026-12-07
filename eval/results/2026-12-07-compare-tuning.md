# Extraction accuracy: before vs after vs sonnet (tuning set)

5 pages, the same in every run. Gold answers drafted by Claude from the saved pages; not checked line by line by a person.
The prompt was improved while looking at these same pages, so the scores may be higher than on adverts it has never seen; this is not an independent test set.

| Field | before (claude-haiku-5-5, v1) | after (claude-haiku-5-5, v2) | sonnet (claude-sonnet-5-5, v2) |
|---|---|---|---|
| title | 100% | 100% | 100% |
| company | 80% | 80% | 100% |
| location | 100% | 100% | 100% |
| deadline | 100% | 100% | 80% |
| visa_sponsorship | 80% | 80% | 100% |
| salary | 100% | 100% | 100% |
| must_have | F1 0.82 | F1 0.86 | F1 0.86 |
| nice_to_have | F1 0.85 | F1 0.90 | F1 0.83 |
| cost of the whole run | $0.0074 (15 calls) | $0.0083 (15 calls) | $0.1636 (15 calls) |
