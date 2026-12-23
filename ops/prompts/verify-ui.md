## UI node

This node changes what people see, and a human decides on its look after you. Find what reading the code can't show. Do this after the steps above, in your copy.

1. **Run it.** Write a temporary Playwright config and spec, and run them with `pnpm exec playwright test -c <config>`. Let the config's `webServer` start the app; don't start servers yourself. Use `USE_MOCK=true`, `DEMO_PASSWORD=mock-password` and the mock fixtures only.
2. **Look.** Screenshot every changed route at 1440×900, 390×844 and 320×568, and the matching state of the approved prototype that `DESIGN.md` names. Open the images with Read and compare them: position, spacing, line breaks, icons, colour, missing or extra parts.
3. **Measure.** No horizontal overflow. Controls side by side have the same height. The computed colour of borders, text and fills is the token `DESIGN.md` names; a class in the source can fail to apply. When a shared component changed, measure the other routes that use it too.
4. **Operate it with the keyboard.** Tab order follows the visual order. A dialog takes focus, keeps it, closes on Escape and gives it back. An open menu closes when a dialog opens. Try the error state and the empty state.

Put each visible defect in `gaps`, starting with `UI:`, with the route, the width and what you measured or saw. Leave out what the issue accepts or gives to a later node. `merge` also needs no `UI:` entry that a user would notice.
