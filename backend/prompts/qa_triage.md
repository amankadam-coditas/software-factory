The factory ran your new tests. These failed:

```text
{{ failures }}
```

Decide, for each failing test, who is wrong, by comparing it with the spec's contracts and
the request text above:

- The **test** is wrong when it asserts something that contradicts the spec (wrong status
  code, wrong identifier, invented behaviour, wrong expected value). Fix the test now, in
  the files you were given. You have one attempt.
- The **code** is wrong when the test matches the spec and the implementation does not.
  Do not touch the test and do not edit source code.

Answer with exactly one JSON object at the end: `{"test_wrong": ["test id", ...],
"code_wrong": ["test id", ...]}`. Use the ids as listed above.
