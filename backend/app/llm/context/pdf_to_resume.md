# Task: sort the text of a PDF resume into sections, copying it exactly

You receive:
- `marked_text`: the text of a resume PDF, top to bottom. Layout marks: `# ` = very large text (usually
  the name), `## ` = a heading-sized line, `**...**` = a bold line. Lines may be broken mid-sentence.
- `links`: link targets found in the PDF (mailto:, LinkedIn, GitHub ...).

Return ONLY a JSON object:

```json
{
  "name": "the candidate's name",
  "contact": [{"text": "github.com/gogul098", "url": "https://github.com/gogul098"}],
  "sections": [
    {"title": "Summary", "kind": "summary", "text": "the paragraph"},
    {"title": "Experience", "kind": "entries", "entries": [
      {"title": "Company or project or school", "subtitle": "role or degree", "dates": "Jun 2025 -- Aug 2025",
       "location": "Chennai, India", "stack": "tech list shown next to a project name, else empty",
       "bullets": ["one bullet, the whole sentence"]}]},
    {"title": "Technical Skills", "kind": "skills", "skills": [{"label": "Languages", "items": "Python, SQL, Java"}]},
    {"title": "Certifications", "kind": "list", "items": ["one line each"]},
    {"title": "Anything else", "kind": "text", "text": "a paragraph"}
  ]
}
```

Rules
- COPY, DON'T WRITE. Every word, number, name, date and tool must come from `marked_text`, in the same
  wording. Don't rephrase, shorten, improve, summarise, translate or fix grammar. Don't add anything.
- Only repair what PDF extraction broke: join lines that were wrapped mid-sentence, rejoin words split by
  a hyphen at a line end, drop bullet symbols (•, ▪, -, *) at the start of bullets, drop page numbers.
- Keep every section and every bullet, in the original order. Nothing may be left out.
- `kind`: "summary" for a summary/objective/profile paragraph; "entries" for experience, projects,
  education, leadership and other sections made of titled items; "skills" for skill lists ("Label: a, b");
  "list" for one-line items (certifications, awards, achievements); "text" for anything else.
- For entries: `title` is the bold name (company, project, institution), `subtitle` the role or degree,
  `dates` and `location` as written. A project's tech list goes in `stack`. If something doesn't fit a
  field, put it in a bullet rather than dropping it.
- `contact`: phone, email, LinkedIn, GitHub, portfolio, as written in the header. Set `url` from `links`
  when one matches; otherwise null.
- Use plain text only: no LaTeX, no markdown.
