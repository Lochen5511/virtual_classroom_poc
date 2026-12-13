const app = document.querySelector("#app");
const nav = document.querySelector("#nav");
const notice = document.querySelector("#notice");
const statuses = {READY:"待開始", RUNNING:"進行中", PAUSED:"已暫停", COMPLETED:"已結束"};
let me, attempt, mode = null, draft = "", audience = "PUBLIC", target = "S01", pending = null, busy = false;

function el(tag, content, attrs = {}) {
  const node = document.createElement(tag);
  if (content !== undefined && content !== null) node.textContent = content;
  for (const [key,value] of Object.entries(attrs)) node.setAttribute(key, value);
  return node;
}
function section(parent, title, className = "card") {
  const s = el("section", null, {class:className});
  if (title) s.append(el("h2", title));
  parent.append(s);
  return s;
}
async function req(path, method = "GET", body) {
  const response = await fetch("/api/" + path, {method, headers:body ? {"Content-Type":"application/json"} : {},
    body:body && JSON.stringify(body)});
  const data = await response.json();
  if (!response.ok) {
    const error = new Error(data.message);
    error.status = response.status;
    throw error;
  }
  return data;
}
function msg(text = "") { notice.textContent = text; }
function modeBanner(parent) {
  if (!mode) return;
  const box = el("div", null, {class:"mode-banner" + (mode.mode === "AI" ? " ai" : "")});
  box.append(el("strong", mode.mode === "AI" ? "AI連線模式" : "合成示範模式"));
  box.append(el("span", mode.mode === "AI"
    ? "（" + mode.provider + "／" + mode.model + "）"
    : "（未設定AIKEY，使用固定規則）"));
  if (mode.notice) box.append(el("small", mode.notice));
  parent.append(box);
  return box;
}
function button(parent, label, handler, secondary = false) {
  const b = el("button", label, {type:"button", class:secondary ? "secondary" : ""});
  b.addEventListener("click", async () => {
    b.disabled = true;
    msg();
    try { await handler(); } catch (error) { msg(error.message); }
    finally { b.disabled = false; }
  });
  parent.append(b);
  return b;
}
function link(parent, label, path) {
  parent.append(el("a", label, {href:"/api/" + path, class:"action secondary"}));
}
function field(parent, label, tag = "input", attrs = {}) {
  const wrapper = el("label", label);
  const input = el(tag, null, attrs);
  wrapper.append(el("br"), input);
  parent.append(wrapper);
  return input;
}
function selection(parent,label, options,value) {
  const select = field(parent,label,"select");
  for (const [key,text] of options) select.append(el("option",text,{value:key}));
  if (value) select.value = value;
  return select;
}
function login() {
  me = null;
  nav.replaceChildren();
  app.replaceChildren();
  const card = section(app,"登入演練平台","card login");
  card.append(el("p","請使用啟動程式時發給你的本機示範帳號。"));
  modeBanner(card);
  const form = el("form");
  card.append(form);
  const name = field(form,"帳號","input",{autocomplete:"username",required:""});
  const password = field(form,"密碼","input",{type:"password",autocomplete:"current-password",required:""});
  form.append(el("button","登入",{type:"submit"}));
  form.onsubmit = async (event) => {
    event.preventDefault();
    try { me = await req("login","POST",{name:name.value,password:password.value}); msg(); await home(); }
    catch(error) { msg(error.message); }
  };
}
async function home() {
  const [scenarios,attempts] = await Promise.all([req("scenarios"),req("attempts")]);
  attempt = null;
  nav.replaceChildren(el("span",me.role === "trainee" ? "師資生" : "師培教師"));
  button(nav,"登出",async () => { await req("logout","POST",{}); draft = ""; pending = null; login(); },true);
  app.replaceChildren();
  const hero = section(app,null,"hero");
  hero.append(el("h1","國小虛擬教室孿生平台"),el("p","透過文字演練小組轉場、學生回應與班級收整。"));
  modeBanner(hero);
  const deck = section(app,"已發布情境");
  for (const s of scenarios) {
    const item = el("div",null,{class:"entry"});
    item.append(el("h3",s.title),el("p",s.brief),el("small",s.id + " · 版本 " + s.version + " · 六名合成學生"));
    if (me.role === "trainee") button(item,"建立演練",async () => {
      attempt = await req("attempts","POST",{scenario:s.id,version:s.version}); draft = ""; render();
    });
    deck.append(item);
  }
  if (me.role === "instructor") {
    const admin = section(app,"情境與班群管理");
    link(admin,"匯出班群紀錄","cohorts/" + me.cohort + "/export");
    button(admin,"編輯情境草稿",async () => profileEditor(scenarios[0]),true);
    const days = field(admin,"新演練保存天數","input",{type:"number",min:"1",max:"365",value:"30"});
    const limit = field(admin,"每人同時保留筆數","input",{type:"number",min:"1",max:"365",value:"30"});
    button(admin,"儲存班群設定",async () => {
      await req("cohorts/" + me.cohort + "/settings","PATCH",{days:Number(days.value),maxAttempts:Number(limit.value)});
      msg("班群設定已儲存");
    },true);
  }
  const history = section(app,me.role === "trainee" ? "我的演練" : "班群演練");
  if (!attempts.length) history.append(el("p","目前沒有演練紀錄。"));
  for (const a of attempts) {
    const label = [a.scenario.title,statuses[a.status],a.turns.length + "回合",a.owner,new Date(a.created*1000).toLocaleString("zh-TW",{timeZone:"Asia/Taipei"})].join(" · ");
    const row = el("p");
    button(row,label,async () => { attempt = await req("attempts/" + a.id + "/replay"); draft = ""; render(); },true);
    history.append(row);
  }
}
async function profileEditor(template) {
  const profiles = await req("class-profiles");
  app.replaceChildren();
  const card = section(app,"合成情境草稿");
  button(card,"回工作區",home,true);
  let current = profiles[0];
  const chosen = selection(card,"選擇草稿",[["","新增草稿"],...profiles.map(p => [p.id,p.draft.title || p.id])],current?.id);
  const title = field(card,"情境名稱");
  const brief = field(card,"任務說明","textarea");
  const roleFields = {};
  const labels = {strength:"優勢",knowledge:"先備知識",tendency:"參與傾向",trigger:"觸發條件",support:"支持線索"};
  for (const [id,role] of Object.entries(template.roles)) {
    const box = el("details");
    box.append(el("summary",id + " · " + role.group));
    roleFields[id] = Object.fromEntries(Object.entries(labels).map(([k,l]) => [k,field(box,l)]));
    card.append(box);
  }
  const confirmed = field(card,"已審閱角色、來源與四領域形成性規準","input",{type:"checkbox"});
  function load() {
    current = profiles.find(p => p.id === chosen.value);
    const d = current?.draft || template;
    title.value = d.title || ""; brief.value = d.brief || ""; confirmed.checked = false;
    for (const [id,fields] of Object.entries(roleFields)) for (const [key,input] of Object.entries(fields)) input.value = d.roles?.[id]?.[key] || "";
  }
  chosen.onchange = load; load();
  async function save() {
    const roles = {};
    for (const [id,fields] of Object.entries(roleFields)) roles[id] = {
      group:template.roles[id].group,...Object.fromEntries(Object.entries(fields).map(([k,v]) => [k,v.value]))};
    const data = {title:title.value,brief:brief.value,roles,source:template.source,rubric:template.rubric,revision:current?.revision};
    const saved = await req("class-profiles" + (current ? "/" + current.id : ""),current ? "PATCH" : "POST",data);
    if (!current) { profiles.push(saved); chosen.append(el("option",saved.draft.title,{value:saved.id})); }
    else profiles[profiles.indexOf(current)] = saved;
    current = saved; chosen.value = saved.id;
  }
  button(card,"儲存草稿",async () => { await save(); msg("草稿已儲存"); },true);
  button(card,"發布新版本",async () => {
    if (!confirmed.checked) throw new Error("請先確認已審閱設定。");
    await save();
    await req("class-profiles/" + current.id + "/publish","POST",{revision:current.revision,confirmed:true});
    await home(); msg("情境已發布");
  });
}
function storageKey() { return "poc.pending." + me.name + "." + attempt.id; }
function makeId() { return crypto.randomUUID ? crypto.randomUUID() : Array.from(crypto.getRandomValues(new Uint32Array(4))).join("-"); }
async function control(action, data = {}) {
  if (busy) return;
  const key = storageKey();
  if (!pending) pending = JSON.parse(sessionStorage.getItem(key) || "null");
  if (pending && (pending.action !== action || JSON.stringify(pending.data) !== JSON.stringify(data))) {
    throw new Error("有一筆未確認的指令，請先重試原指令。");
  }
  if (!pending) pending = {action,data,body:{...data,commandId:makeId(),version:attempt.version}};
  sessionStorage.setItem(key,JSON.stringify(pending));
  busy = true;
  try {
    attempt = await req("attempts/" + attempt.id + "/" + action,"POST",pending.body);
    sessionStorage.removeItem(key); pending = null;
    if (action === "commands" && data.kind === "SPEAK") draft = "";
    render();
    if (attempt.mail && attempt.mail.sent === false && attempt.mail.status !== "disabled") {
      msg("第" + attempt.turns.length + "回合已保存，但紀錄郵件未寄出（" + attempt.mail.status + "）。");
    }
  } catch(error) {
    if (error.status && error.status < 500) { sessionStorage.removeItem(key); pending = null; }
    render();
    throw error;
  } finally { busy = false; }
}
function transcript(parent, a) {
  if (a.incomplete) parent.append(el("p","紀錄不完整，僅顯示可用片段。"));
  const list = el("div",null,{class:"timeline",tabindex:"0","aria-label":"回合時間線"});
  for (const t of a.turns) {
    const d = el("details");
    if (t.number === a.turns.length) d.open = true;
    d.append(el("summary","第" + t.number + "回合 · " + clock(t.seconds) + " · " + t.phase));
    for (const m of t.messages) {
      const p = el("p",m.speaker + (m.target ? " → " + m.target : " · 全班") +
        (m.audience === "TARGET_PRIVATE" ? " · 私下" : "") + "｜" + m.text,
        {id:m.id,class:"entry" + (m.audience === "TARGET_PRIVATE" ? " private" : "")});
      p.append(el("small"," [" + m.source + "]")); d.append(p);
    }
    for (const c of t.changes) d.append(el("p",c.id + " " + c.status + " · " + c.reason,{class:"muted"}));
    d.append(el("small",t.interpretation)); list.append(d);
  }
  if (!a.turns.length) list.append(el("p","尚無已提交回合。"));
  parent.append(list);
}
function clock(s) { return String(Math.floor(s/60)).padStart(2,"0") + ":" + String(s%60).padStart(2,"0"); }
function render() {
  const a = attempt;
  pending = JSON.parse(sessionStorage.getItem(storageKey()) || "null");
  app.replaceChildren();
  const hero = section(app,null,"hero");
  button(hero,"回工作區",home,true);
  hero.append(el("h1",a.scenario.title),el("p",a.scenario.brief));
  modeBanner(hero);
  const status = el("div",null,{class:"controls"});
  status.append(el("span",clock(a.turns.length*30) + " / 12:00",{class:"clock"}),
    el("span",statuses[a.status] + " · " + a.phase + " · " + a.turns.length + "/24回合"));
  hero.append(status,el("progress",null,{value:a.turns.length,max:24,"aria-label":"模擬課堂進度"}));
  const ops = el("div",null,{class:"controls"}); hero.append(ops);
  const owner = me.name === a.owner;
  if (owner && pending) button(ops,"重試原指令",() => control(pending.action,pending.data));
  if (owner && a.status === "READY") button(ops,"開始演練",() => control("start"));
  if (owner && a.status === "RUNNING") button(ops,"暫停",() => control("pause"),true);
  if (owner && a.status === "PAUSED") button(ops,"繼續",() => control("resume"));
  if (owner && ["RUNNING","PAUSED"].includes(a.status)) button(ops,"提前結束",() => control("end"),true);
  if (a.turns.length || a.status === "COMPLETED") link(ops,"匯出紀錄","attempts/" + a.id + "/export");
  const cols = el("div",null,{class:"columns"}); app.append(cols);
  const left = el("div"), right = el("div"); cols.append(left,right);
  const room = section(left,"2D教室");
  room.append(el("p","黑板 · 校園節水任務",{class:"board"}));
  const latest = a.turns.at(-1);
  for (const group of ["甲組","乙組"]) {
    room.append(el("h3",group));
    const seats = el("div",null,{class:"seats"});
    for (const [id,role] of Object.entries(a.scenario.roles).filter(([,r]) => r.group === group)) {
      const box = el("details",null,{class:"seat"});
      box.append(el("summary",id),el("small",latest?.messages.some(m => m.speaker === id && m.audience !== "TARGET_PRIVATE") ? "本回合有公開發言" : "目前未顯示公開發言"));
      box.append(el("p",role.strength + " · " + role.support));
      if (me.role === "instructor") box.append(el("p",[role.knowledge,role.tendency,role.trigger].join(" · ")));
      seats.append(box);
    }
    room.append(seats);
  }
  const events = section(left,"課堂事件");
  for (const e of a.events) events.append(el("p",e.id + " " + e.name + " · " + e.status));
  if (owner && a.status === "RUNNING") {
    const talk = section(right,"教師介入");
    const mode = selection(talk,"發言對象",[["PUBLIC","向全班說"],["TARGET_PUBLIC","公開對指定學生說"],["TARGET_PRIVATE","私下提醒"]],audience);
    const pupil = selection(talk,"指定學生",Object.keys(a.scenario.roles).map(id => [id,id]),target);
    pupil.closest("label").hidden = audience === "PUBLIC";
    mode.onchange = () => { audience = mode.value; pupil.closest("label").hidden = audience === "PUBLIC"; };
    pupil.onchange = () => { target = pupil.value; };
    const words = field(talk,"教師發言","textarea"); words.value = draft;
    const count = el("small",Array.from(draft).length + " / 1000字");
    words.oninput = () => { draft = words.value; count.textContent = Array.from(draft).length + " / 1000字"; };
    talk.append(count);
    const tools = el("div",null,{class:"controls"}); talk.append(tools);
    button(tools,"送出回合",() => control("commands",{kind:"SPEAK",text:words.value,audience:mode.value,target:mode.value === "PUBLIC" ? null : pupil.value}));
    button(tools,"觀察30秒",() => control("commands",{kind:"OBSERVE"}),true);
  }
  transcript(section(right,"演練時間線"),a);
  if (a.retry_of) button(section(left,"前後對照"),"查看來源演練",async () => {
    const result = await req("attempts/" + a.id + "/compare");
    const panel = section(left,"兩次演練紀錄");
    panel.append(el("p",result.previous ? result.differences.length ? "設定差異 · " + result.differences.join("、") : "同起點與設定" : "來源紀錄已無法存取。"));
    if (result.previous) transcript(panel,result.previous);
  },true);
  if (a.status === "COMPLETED") results(left,right,a,owner);
}
function results(left,right,a,owner) {
  const panel = section(right,"形成性回饋");
  if (owner) button(panel,a.feedback.length ? (mode?.mode === "AI" ? "重新產生AI草稿" : "重新產生示範草稿")
    : (mode?.mode === "AI" ? "產生AI草稿" : "產生示範草稿"),() => control("feedback"));
  if (!a.feedback.length) panel.append(el("p","目前沒有回饋草稿。"));
  for (const r of a.feedback) {
    panel.append(el("h3",r.code + " · " + r.label),el("p",r.status + "｜" + r.description));
    panel.append(el("small","草稿來源：" + (r.draftSource || "示範規則")));
    if (r.evidence) {
      const anchor = el("a","查看第" + r.evidence.id.split(":")[1] + "回合原話",{href:"#"+r.evidence.id});
      anchor.onclick = () => { document.getElementById(r.evidence.id)?.closest("details")?.setAttribute("open",""); };
      panel.append(anchor,el("blockquote",r.evidence.text));
    }
    panel.append(el("p","下次可試｜"+r.next),el("small",r.limitation));
  }
  const review = section(right,"師培教師評閱");
  for (const r of a.reviews) review.append(el("p",r.by + " · " + new Date(r.at*1000).toLocaleString("zh-TW",{timeZone:"Asia/Taipei"})),el("blockquote",r.text));
  if (me.role === "instructor") {
    const words = field(review,"質性評閱","textarea",{maxlength:"2000"});
    button(review,"儲存教師評閱",async () => {
      attempt = await req("attempts/" + a.id + "/review","PUT",{text:words.value,revision:a.reviews.length}); render();
    });
  }
  if (!owner) return;
  const survey = section(left,"試用問卷（選填）");
  if (a.survey) survey.append(el("p",a.survey.status));
  const fields = Object.entries({operation:"操作體驗",reaction:"學生反應合理性",feedback:"回饋可用性",next:"下一步調整"}).map(([key,label]) => {
    const input = field(survey,label,"textarea",{maxlength:"500"});
    input.value = a.survey?.answers?.[key] || "";
    return [key,input];
  });
  async function saveSurvey(skipped) {
    attempt = await req("attempts/" + a.id + "/survey","PUT",{skipped,answers:Object.fromEntries(fields.map(([key,input]) => [key,input.value]))}); render();
  }
  button(survey,"儲存試用意見",() => saveSurvey(false));
  button(survey,"略過",() => saveSurvey(true),true);
  const actions = section(left,"演練管理");
  button(actions,"同起點重練",async () => {
    attempt = await req("attempts/" + a.id + "/retry","POST",{}); draft = ""; pending = null; render();
  });
  button(actions,"刪除本次演練",async () => {
    if (window.confirm("確定刪除本次演練、回饋及問卷？")) { await req("attempts/" + a.id,"DELETE"); await home(); }
  },true);
}
(async () => {
  try {
    mode = await req("mode");
    me = await req("me"); await home();
  }
  catch(error) { login(); if (error.status !== 401) msg(error.message); }
})();
