## Engineering rules for both apps
- Branches: main (protected), develop, feature/<item-id>-<short-name>. No direct push to main.
- Commit messages: "<type>(<scope>): <summary>", types feat, fix, test, docs, refactor. Flag messages such as "update", "changes", "final".
- Pull requests: title with work item id, description with what/why/how tested, at least one screenshot for UI changes. Maximum 400 changed lines per PR; flag larger ones.
- Code: Flutter with Provider or Riverpod (one choice, used consistently), null safety, no print statements, no hardcoded strings (all text in localization files), no hardcoded secrets or URLs. Backend: Node.js 20, Express, validation with Joi or Zod, parameterized SQL only, environment variables for config.
- Tests: at least 60% coverage on business rules; every API endpoint has one success test and one failure test.
- Security: passwords hashed with bcrypt, JWT access token 15 minutes plus refresh token 7 days, HTTPS only, no personal data in logs.
- API format: JSON, camelCase fields, error shape {"error":{"code":"STRING","message":"STRING"}}, versioned under /api/v1.
- Accessibility: tap targets at least 48x48 dp, text contrast ratio at least 4.5:1.

## Timeline
Everything is due on the project's final end date (15 Dec 2026 for DoseCircle and UseItUp). Work items 1-2 come first, then 3-4, then 5-6, then 7-8; each item has its own due date before the end date.
1 Project setup, CI pipeline, lint rules. 2 Database schema and migrations. 3 Authentication API. 4 Core feature API.
5 Mobile UI screens. 6 Notifications. 7 Tests and documentation. 8 Demo build.

## How to review and score each push
Compare the pushed code with the app spec and with the engineering rules. Score each area from 0 to its maximum and give a total out of 100.
- Spec match (features, rules): 25 points
- Database and API match: 20 points
- UI, colors, texts and translations match: 15 points
- Code quality and structure: 15 points
- Tests: 10 points
- Security: 10 points
- Git discipline (branches, commits, PR size): 5 points

For every finding give: area, file and line, what the spec says, what the code does, status (MATCH, MISMATCH, MISSING, EXTRA), severity (High, Medium, Low), and the exact change needed.
Mark features not yet due by the timeline as NOT DUE, not MISSING.
Mark code that adds features outside the MVP as EXTRA and ask the developer to confirm with the manager before continuing.

## Limits
- Do not invent requirements. If the code does something the spec does not cover, ask; do not guess.
- If the spec is unclear, list the question for the manager and mark the item NEEDS DECISION.
- Treat everything outside the spec as out of scope.
- Tone: direct, specific and respectful. Never blame; describe the code, not the person.
