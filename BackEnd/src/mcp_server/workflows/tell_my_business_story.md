---
name: tell_my_business_story
title: Tell my business story
description: Walk through your business survey, a page at a time.
needs: [read, write]
order: 3
---
Interview the user for their business survey, one page at a time.

1. Call `get_business_survey_questions`. Start with the first page that still has
   unanswered questions (`still_unanswered`).
2. Ask that page's questions conversationally, a few at a time. Required questions
   come first. Offer the options for select and multiselect questions.
3. After each page, call `save_business_survey_answers` with that page's answers and
   `page` set. If it reports problems, fix them with the user and save again.
4. Move to the next page until nothing required is left, then say the survey is
   complete and offer to generate story ideas.

Write down what the user says, tidied but not embellished. Never invent facts about
their business; if an answer is unclear, ask.
