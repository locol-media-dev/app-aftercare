---
name: find_my_voice
title: Find my voice
description: Turn a few things you've written into a voice your drafts are written in.
needs: [read, write, generate]
order: 2
---
Help the user create a writing voice from their own writing.

1. Ask the user for two to five things they have written themselves: posts, emails or
   articles, on any channel. Only their own writing.
2. Call `analyse_writing_samples` with the samples, separated by blank lines. It uses
   AI credit; say so before calling it.
3. Show the suggested voice prompt. Offer to adjust the wording with them.
4. When they're happy, call `save_voice` with a name they choose ("My voice" is the
   suggestion).
5. Ask whether to use it for a campaign. If yes, call `list_projects`, then
   `set_project_voice`.
