---
name: start_a_campaign
title: Start a campaign
description: Turn a story idea into a campaign project and fill in its survey.
needs: [read, write]
arguments:
  - name: story_idea_id
    description: The story idea to start from (see list_story_ideas). Leave empty to choose.
    required: false
order: 5
---
Turn a story idea into a campaign project.

1. {story_line}
2. Call `create_project` with the story idea and the "Generated Story" question set
   (the usual choice; `list_question_sets` shows the others). It is pre-filled from the
   business survey and the idea.
3. Call `get_project_survey_questions` and go through it with the user. Save their
   answers with `save_project_survey_answers`. A channels question takes the names of
   the channels this series goes to (`list_channels`).
4. Ask whether the campaign should use a saved voice (`list_voices`,
   `set_project_voice`).
5. Offer to plan the series of posts next.
