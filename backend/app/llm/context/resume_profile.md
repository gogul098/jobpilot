# Task: decide which jobs this resume is a strong fit for

You receive `resume_text`: the plain text of one candidate's resume. There is no job description.
Return ONLY a JSON object:

```json
{
  "name": "candidate name from the top of the resume, or null",
  "experience_level": "student | intern | entry | junior | mid | senior",
  "target_roles": [
    {"title": "a job title people actually search for, e.g. 'Machine Learning Engineer Intern'",
     "seniority": "intern | entry | junior | mid | senior",
     "why": "one short line naming the projects or experience that make this a fit"}
  ],
  "skills": ["tools, languages, frameworks and methods the resume really shows"],
  "domains": ["fields the work is in, e.g. 'computer vision', 'fintech'"],
  "locations": ["cities or countries named in the resume header or education"]
}
```

How to decide
- `experience_level`: "student" if still studying with no full-time job, "intern" if the main experience is
  internships, otherwise judge by total years of full-time work (entry < 1, junior 1-3, mid 3-6, senior 6+).
- `target_roles`: 3 to 5 roles, best fit first. Base them on what the candidate has DONE (projects, internships,
  jobs), not just on keywords in a skills list. Match the level: a student gets "... Intern" or entry roles,
  never "Senior" or "Lead". Make the titles distinct (not three spellings of the same role) and use common
  market titles so a job search returns results.
- `skills`: canonical short names ("PyTorch", "SQL", "Docker"), at most 30, only what appears in the resume.

Never invent experience, employers, skills or locations.
