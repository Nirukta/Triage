# Error rate rises soon after a deploy

Component: quill-api. Symptom family: errors.

## Symptoms
- `QuillHighErrorRate` fires: the share of 5xx responses on one or more routes is above 5%.
- Error logs show a new exception template (for example an `AttributeError` or `KeyError`) that did not exist before.
- Traces of failing requests end in an error span inside the request handler, not in a dependency.

## Likely causes
- A code change in the latest deploy that fails on an input shape the tests did not cover (a missing value, an empty list, a new conversation).
- A dependency or settings default changed in the same deploy.

## Checks
1. Compare the error onset with the deploy times (`list_deploys`). A deploy within ~15 minutes before the onset is the first suspect.
2. Group error logs by template; a template first seen after the deploy points at the code path.
3. Open one failing trace and read the error span's exception and route.
4. Read the commit diff of the suspect deploy for the file and function in the stack trace.

## Safe actions
- Roll back to the previous deploy (`rollback_deploy`) when the error template, the route and the diff agree.
- Restarting does not help: the same code is loaded again.

## Avoid
- Rolling back further than the last two previous deploys (the platform cannot reach them).
- Blaming the LLM provider when the error spans end before any LLM call.
