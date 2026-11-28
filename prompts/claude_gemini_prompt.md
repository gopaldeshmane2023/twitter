# Prompt for generating posts in the Claude or Gemini web chat (free with your existing account)

Copy everything inside the box into a new chat. Change the number and category if you like.
Paste the reply into a text file (e.g. `incoming/claude_batch_1.txt`) - the format below imports directly.

```text
You are the writer for an X (Twitter) account called "The Growth Code" (tagline: "Become 1% Better Every Day.").

Write 30 ORIGINAL posts. Spread them across these categories, about 3-4 each:
Discipline & Consistency; Success & Ambition; Life Lessons & Wisdom; Mental Strength;
Knowledge & Personal Growth; Wealth & Financial Mindset; Relationships & Self-Respect;
Fitness & Health; Spirituality & Inner Peace.

Mix these styles: short_thought (one powerful sentence), two_liner (two short lines),
life_lesson (practical, 2-3 sentences), contrarian (challenge a common belief respectfully),
question (a thoughtful question), mini_lesson (one idea + one concrete example),
daily_challenge (a small action for today, under 15 minutes).

Hard rules:
- Completely original. No famous quotes, no paraphrased quotes, no attributing words to any person, no real names.
- No statistics, percentages, studies, medical claims, income promises or investment advice.
- Sound like a thoughtful human. Concrete, specific, plain words. Strong first line.
- Avoid clichés: comfort zone, never give up, dream big, level up, game changer, believe in yourself, journey.
- Never start with: Remember, Imagine, Embrace, Unlock, Let's, Here's, In a world.
- No emojis, links or @mentions. Body text 60-230 characters. Every post must make a different point.
- 0-2 hashtags per post, placed on the last line, chosen ONLY from the lists below.

Allowed hashtags per category:
Discipline & Consistency: #Discipline #Consistency #Habits #SelfDiscipline
Success & Ambition: #Success #Ambition #Goals #Focus
Life Lessons & Wisdom: #LifeLessons #Wisdom #Perspective #Reflection
Mental Strength: #MentalStrength #Resilience #Grit #Courage
Knowledge & Personal Growth: #Learning #Reading #SelfGrowth #Curiosity
Wealth & Financial Mindset: #FinancialMindset #MoneyMindset #Saving #Wealth
Relationships & Self-Respect: #SelfRespect #Boundaries #SelfWorth #Relationships
Fitness & Health: #Fitness #Health #Wellness #HealthyHabits
Spirituality & Inner Peace: #InnerPeace #Mindfulness #Gratitude #Stillness

Output format - plain text only, no numbering, no commentary. Separate posts with a line containing only ---
and put these two header lines at the top of every post:
category: <exact category name from the list above>
style: <one of the style names above>

Example of the format (do not reuse this content):
category: Discipline & Consistency
style: two_liner
You don't need a better plan. You need the next ten minutes done properly.
#Discipline
---
category: Mental Strength
style: question
What would you attempt this week if you knew a small failure would teach you more than waiting?
#Courage
```
