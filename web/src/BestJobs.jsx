import { useState } from "react";
import { api } from "./api.js";
import { JobResults } from "./Apply.jsx";

const LEVEL = { student: "Student", intern: "Intern", entry: "Entry level", junior: "Junior", mid: "Mid level", senior: "Senior" };

/**
 * Best jobs for your resume: no job description needed.
 * Uses the analysed job's resume if there is one, otherwise uploads the chosen resume (PDF or .tex) on its own
 * and deletes it from the server as soon as the results are in.
 */
export default function BestJobs({ token, file, jobId, analysis, tracker, onTailor, needKey }) {
  const [location, setLocation] = useState("");
  const [remote, setRemote] = useState(false);
  const [state, setState] = useState("idle"); // idle | working | done
  const [steps, setSteps] = useState([]);
  const [rec, setRec] = useState(null);
  const [msg, setMsg] = useState("");

  async function find() {
    setMsg(""); setSteps([]);
    if (!token) { needKey(); setMsg("Add your access token first (key button, top right)."); return; }
    if (!file && !(jobId && analysis)) { setMsg("Add your resume (PDF or .tex) above first."); return; }
    setState("working");
    let id = null, temp = false;
    try {
      let r;
      if (jobId && analysis) r = await api.recommendFor(token, jobId, { location, remote });
      else { r = await api.recommend(token, file, location, remote); temp = true; }
      id = r.job_id;
      await api.watch(token, id, r.from, "recommended", (ev) => setSteps((s) => [...s, ev.message || ev.stage]));
      const data = await api.job(token, id);
      setRec(data.recommend);
      setState("done");
    } catch (e) { setMsg(e.message); setState(rec ? "done" : "idle"); }
    if (temp && id) api.remove(token, id).catch(() => {});
  }

  const p = rec?.profile;
  return (
    <section className="card best">
      <span className="card-title">Best jobs for your resume</span>
      <p className="note top">No job posting needed. JobPilot reads your resume, picks the roles it fits best, searches
        for open jobs, and ranks them by how much of each job your resume already shows.</p>
      <div className="best-form">
        <label>Where<input type="text" value={location} onChange={(e) => setLocation(e.target.value)} placeholder="e.g. Bengaluru (default: from your resume)" /></label>
        <label className="check-inline"><input type="checkbox" checked={remote} onChange={(e) => setRemote(e.target.checked)} /> Remote only</label>
        <button className="btn" onClick={find} disabled={state === "working"}>
          {state === "working" ? "Searching..." : rec ? "Search again" : "Find my best jobs"}
        </button>
      </div>
      {state === "working" && (
        <ul className="mini-steps" aria-live="polite">
          {(steps.length ? steps : ["Sending to the server"]).map((s, i, a) => <li key={i} className={i === a.length - 1 ? "now" : "ok"}>{s}</li>)}
        </ul>
      )}
      {msg && <p className="error" role="alert">{msg}</p>}

      {rec && (
        <>
          <div className="profile">
            <span className="chip must">{LEVEL[p.experience_level] || p.experience_level}</span>
            <span className="chip">{rec.location}{rec.remote ? ", remote" : ""}</span>
            {p.domains?.slice(0, 4).map((d) => <span className="chip" key={d}>{d}</span>)}
          </div>
          <h3>Roles you fit best</h3>
          <ol className="roles">
            {rec.roles.map((r) => (
              <li key={r.title}>
                <div><b>{r.title}</b>{r.why && <span>{r.why}</span>}</div>
                <a className="btn small ghost" href={r.linkedin_search} target="_blank" rel="noreferrer">See on LinkedIn</a>
              </li>
            ))}
          </ol>
          <h3>Open jobs, best fit first</h3>
          <JobResults res={rec} tracker={tracker} onTailor={onTailor} showRole />
        </>
      )}
    </section>
  );
}
