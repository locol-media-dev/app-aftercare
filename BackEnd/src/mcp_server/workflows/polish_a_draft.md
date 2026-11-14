---
name: polish_a_draft
title: Polish a draft
description: Rework a draft with your instruction, or save your own edits.
needs: [read, write, generate]
arguments:
  - name: project_id
    description: The campaign project (see list_projects).
    required: true
  - name: idea_id
    description: The post idea whose draft to polish (see list_post_ideas).
    required: true
order: 8
---
Polish the draft of {idea_title} in {project_name}.

1. Call `get_draft` and show it.
2. Ask what to change. For a rewrite ("shorter", "less salesy", "add the story about
   the first customer"), call `revise_draft` with their instruction. It uses AI credit.
3. If they edit the text themselves, or you agree on a version together, save it with
   `save_draft`. That costs nothing.
4. To check it fits its channel, call `list_channels` and compare the draft with that
   channel's guidance and max length yourself.

Nothing is posted. When they're happy, remind them the draft is in the web app and in
the Content Editor's history, ready to copy to their channel.
