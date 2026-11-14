---
name: plan_the_series
title: Plan the series
description: Break a campaign into a series of post ideas you agree with.
needs: [read, write, generate]
arguments:
  - name: project_id
    description: The campaign project (see list_projects).
    required: true
order: 6
---
Plan the series of posts for {project_name}.

1. Call `list_post_ideas` for the project. If it already has ideas, show them and ask
   whether to keep and edit them or generate new ones: generating replaces them.
2. To generate, call `generate_post_ideas` (with `confirm_replace: true` only if they
   agreed). It uses AI credit. The first idea always introduces the series.
3. Go through the list with the user. Change ideas with `update_post_idea`, add ones
   they want with `add_post_idea`, and remove ones they don't with `delete_post_idea`
   (show what would go, then confirm).
4. Offer to star the ideas they want to work on first (`set_post_idea_star`).
5. When they agree with the plan, offer to draft the first posts.
