{% include "build_task.md" %}

## Your previous attempt failed verification

The factory ran the checks after your change. This is what failed:

```text
{{ error_excerpt }}
```
{% if violations %}
Scope violations found in your change:
{% for v in violations %}- {{ v }}
{% endfor %}{% endif %}
## Fix it

- Fix the **root cause** shown above, in the code under test.
- Do **not** weaken, skip, delete or rewrite tests to make them pass; never edit an
  existing repo test file.
- Do not widen the scope: revert any change outside the task's files that is not needed.
- Re-run the task's tests before finishing.
