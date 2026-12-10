# Fix: the composer shrinks once a conversation starts

> For: Codex. Author: Claude (plan). Date: 2026-12-10.

## Problem and root cause

The input box on the home view and in a conversation have different proportions. The user wants them the same as before (home view / prototype).

`frontend/src/App.vue` renders the conversation view's `<Composer>` with the `compact` prop (the home view's does not). `Composer.vue` then applies:

- `.composer-box`: `min-height` 129px → 92px, `padding-top` 20px → 14px (outer height 133px → 118px);
- `.composer` width: `calc(100% - 48px)` → `calc(100% - 32px)`;
- the 「Enter 发送 · Shift+Enter 换行」 hint is hidden.

The prototype (`docs/index.html`, `docs/design.md` A.2–A.4) has one composer size for both views. There is no compact variant.

## Changes

1. `frontend/src/App.vue`: remove `compact` from the conversation view's `<Composer>`.
2. `frontend/src/components/shell/Composer.vue`: delete the `compact` prop, its default, the `:class="{ compact }"` binding and the three `.composer-shell.compact` rules.
3. Same file: with the right detail/map panel open the middle column can get narrow (about 300px at an 861px window), where the hint no longer fits on the toolbar line. Hide the hint based on the composer's own width, not the viewport: `container-type: inline-size` on `.composer` plus an `@container` rule (threshold about 420px; pick it by measuring). The existing `@media (max-width: 860px)` hint rule may stay. Check that the slash menu still positions correctly after adding the container.

## Constraints

- The working tree has **uncommitted changes that are not yours** in `App.vue`, `MessageList.vue`, `Sidebar.vue` and `config/models.yaml`, plus untracked files. Keep all of them. No stash, reset, checkout, restore or reformatting. In `App.vue` touch only the `compact` line.
- Do not change `MessageList.vue`.
- Do not commit or push.
- Do not log in as, or modify data of, the user's account. If you need a conversation view in a browser, create a throwaway account and remove only the rows you created.

## Acceptance (report evidence for each)

1. Home and conversation views give the same composer outer height (133px) and `padding-top` (20px), measured in a browser.
2. In a conversation, width is `min(var(--app-content-max), column - 48px)`, with the right panel both closed and open.
3. The hint shows at 1479×869 in both views, and nothing wraps or overflows on the toolbar at 900px width with the right panel open.
4. Multi-line input still auto-grows up to 252px; the message list still scrolls and its last message is not covered.
5. At ≤860px both views use the same mobile size (`min-height` 116px).
6. `npm test` and `npm run build` pass.
