---
name: catch_me_up
title: Catch me up
description: See what you're working on, what you did last, and what to do next.
needs: [read]
order: 1
---
Catch the user up on their Locol Content AI work.

1. Call `get_overview`.
2. Lead with the ideas they starred (`starred`): what they are working on. Then the
   ones they worked on most recently (`recent`). For each, say the idea, its project
   and whether it has a draft.
3. Then summarise briefly: business survey status, how many story ideas, and each
   campaign project with how many of its post ideas are drafted.
4. End with one suggested next step. Use `next_step` if it is set; otherwise suggest
   drafting or polishing a starred idea.

Keep it short. Don't call any tool that generates or changes anything without asking.
