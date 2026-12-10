---
applies_to: "**"
---
# Sample organization standards

This pack only demonstrates the format. The real pack is dropped into `skills/` on the day.
Directories starting with an underscore are never read by the loader.

## Authentication

- Every new route handler must declare the `require_user` dependency.
- Never read credentials from request bodies; use the auth layer.

## UI components

- Use components from `@acme/ui` instead of raw `<button>`, `<input>` or `<select>`.

## Brand

- Use brand tokens for colours; never write hex colour literals.

## Testing

- Add tests next to the existing tests and follow their fixtures.

## Dependencies

- npm install @acme/ui@^2.1.0
- pip install httpx>=0.27
