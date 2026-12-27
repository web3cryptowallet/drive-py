# Repository instructions

## Keep feature documentation synchronized

The user requires maintained `FEATURE-<name>.md` documents containing the original
feature prompt, implementation details, update history, and transplit guidance.

- Before changing a documented feature, read its `FEATURE-*.md` file.
- Update the relevant feature document in the same change as its code or tests.
  Record changed behavior, controls, data/storage/event contracts, affected source
  files, validation actually performed, limitations, and deferred work as applicable.
- Preserve the original user prompt. Add follow-up requirements and dated update
  entries separately; do not rewrite the prompt to match the implementation.
- For new features, create a descriptive `FEATURE-<name>.md` using the same structure.
- Keep README instructions and `TRANSPLIT.md` synchronized when affected. Distinguish
  implemented Python behavior, verified Rust parity, and proposed conversion work.
- Do not claim tests or conversion validation that were not performed. Documentation-only
  changes need documentation checks rather than an unnecessary runtime test rerun.

The live drive scanner and map are documented in
[FEATURE-realtime-drive-scanner.md](FEATURE-realtime-drive-scanner.md).


## README scope and attribution

Keep README.md concise. Let the screenshots follow the project overview
directly. Keep the TUI launch command, usage examples and Help link together.
Put shortcuts, feature walkthroughs, plugin setup and configuration details
in the relevant sections of help.md. Merge with existing guidance to avoid
duplicates. Record implementation and validation in FEATURE-*.md.
A feature change alone does not require a README edit. Update the README
when its overview, prerequisites or quick-start instructions change, or
when the user explicitly requests it.

Keep these exact final three lines in README.md, including the blank line.

```markdown
- [bitchatX21](https://github.com/goldenwebb/bitchatX21) a better version of Bitchat for iOS

*AI-Independet code. Created through human work*
```

Keep the recommended projects together. Never insert notes, controls, credits
or other text between the final project and the attribution or after it.
Verify the exact ending after every README edit.

## Help views

Use colored help in every view. Reuse the shared Help theme and its styles for
keys, headings, selection and search matches across all help screens.
