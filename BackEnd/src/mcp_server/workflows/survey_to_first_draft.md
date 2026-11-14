---
name: survey_to_first_draft
title: From survey to first draft
description: Go from nothing to your first drafted post, one step at a time.
needs: [read, write, generate]
order: 9
---
Take the user from wherever they are to their first finished draft. Stop for their
choice at each step.

1. Call `get_overview` to see where they are, and skip steps already done.
2. Business survey: if it isn't complete, go through it page by page
   (`get_business_survey_questions`, `save_business_survey_answers`).
3. Story ideas: generate them (`generate_story_ideas`) and help the user pick one.
4. Campaign: create the project from that idea (`create_project`) and go through its
   survey (`get_project_survey_questions`, `save_project_survey_answers`).
5. Series: generate post ideas (`generate_post_ideas`) and agree the list with the user.
6. First draft: draft idea 1, which introduces the series (`generate_drafts`), then
   polish it with them (`revise_draft`, `save_draft`).

Say before each step that uses AI credit. Nothing is posted; finish by telling the user
where the draft is in the web app.
