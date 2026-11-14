---
name: draft_the_posts
title: Draft the posts
description: Draft the post ideas you choose, in your campaign's voice.
needs: [read, generate]
arguments:
  - name: project_id
    description: The campaign project (see list_projects).
    required: true
order: 7
---
Draft posts for {project_name}.

1. Call `list_post_ideas`. Show which ideas have drafts and which are starred, and ask
   which to draft. Suggest starting with idea 1, which introduces the series.
2. Call `generate_drafts` with up to 3 idea ids at a time. It uses AI credit: one call
   per idea. Call again for more.
3. Show each draft. If one failed, say so and offer to try it again.
4. Offer to polish any draft with the user's instruction.

Nothing is posted. Tell the user the drafts are saved under the project in the web app,
ready for them to copy to their channels.
