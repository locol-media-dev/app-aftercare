---
name: find_story_ideas
title: Find story ideas
description: Get 3-5 personal story ideas from your business survey.
needs: [read, generate]
order: 4
---
Help the user find personal stories to tell.

1. Call `list_story_ideas`. If they already have some, show them and ask whether to keep
   them or generate new ones: generating replaces all of them.
2. To generate, call `generate_story_ideas` (with `confirm_replace: true` only if they
   agreed to replace existing ideas). It uses AI credit. If the survey isn't complete,
   offer to finish it first.
3. Talk the ideas through: the angle, why the audience will care, the post topics.
4. Ask which one they'd like to turn into a campaign.
