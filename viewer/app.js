// 企業調査ビューワー本体。start(D) は平文版では直接、暗号化版では復号のあとに呼ばれる。
// テーマは合言葉の画面でも効くよう、start より前（スクリプトの読み込み時）に適用する。
(function(){try{const t=localStorage.getItem('viewerTheme');if(t==='dark'||t==='light')document.documentElement.dataset.theme=t}catch(e){}})();
function start(D){
const numeric=new Set(D.numeric),NC=D.columns.length;
let selected=null,selCol=-1,selTd=null,sortCol=-1,sortDir=1,query='',industry='';
// 行の内容は表示区分・折りたたみの変更時だけ変わる。選択は内容と別に更新する。
const rowCache=new Map();let selTr=null;
function selectRow(tr){
 if(selTr)selTr.removeAttribute('class');if(selTd)selTd.classList.remove('selc');
 const pos=selCol>=0?visPos[selCol]:-1; // 論理列番号 → 表示中の列の位置（非表示の列はセルを作らない）
 selTr=tr;selTd=tr&&pos>=0?tr.cells[pos]:null;
 if(selTr)selTr.className='sel';if(selTd)selTd.classList.add('selc');refreshHover()}
const hd=document.getElementById('hd'),tb=document.getElementById('tb'),info=document.getElementById('info'),pop=document.getElementById('pop');
const narrowQuery=matchMedia('(max-width:840px)'),narrow=()=>narrowQuery.matches;
function el(t,txt,cls){const e=document.createElement(t);if(txt!==undefined)e.textContent=txt;if(cls)e.className=cls;return e}
// 開閉の記号はフォントに依存しない SVG のシェブロン（Unicode の小三角は、フォントによって数pxに潰れる）。dir: right=閉じている（展開できる）、down=開いている
const CHEV={right:'M6 3.5L10.5 8L6 12.5',down:'M3.5 6L8 10.5L12.5 6'};
function chev(dir,px,cls){const s=el('span',undefined,'chev'+(cls?' '+cls:''));s.dataset.dir=dir;
 s.innerHTML='<svg viewBox="0 0 16 16" width="'+px+'" height="'+px+'" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="'+CHEV[dir]+'"/></svg>';return s}
// 値の印は表・右パネル・ポップアップで同じ色：前=青い字、非=淡いアンバーの背景、+=値の後ろの小さな上付き。パネルとポップアップではバッジ（.b）
const MK={'前':['mk-p','前年度の枠の値'],'非':['mk-u','非公式'],'+':['mk-m','同順位に別の値あり']};
const BC={'前':' p','非':' u','+':' m'};
function badges(e,m){[...(m||'')].forEach(c=>e.append(el('span',c,'b'+(BC[c]||''))))}
// --- 初任給の折りたたみ：初任給(1列) ⇄ 学位別3列 ⇄ 各学位の内訳。非表示の列は <td> を作らない（visCols＝表示中の論理列番号。行の中身の列番号は変わらない） ---
const FK='viewerSalaryFold';let fold={e:false,d:[false,false,false],s:false,i:false};
try{const s=JSON.parse(localStorage.getItem(FK));if(s&&typeof s.e==='boolean'&&Array.isArray(s.d))fold={e:s.e,d:[0,1,2].map(k=>!!s.d[k]),s:!!s.s,i:!!s.i}}catch(e){}
const DEGREE_NAMES=['学士','修士','博士'];
const shown=i=>{const [r,k]=D.fold[i];return r==='max'?!fold.e:r==='deg'?fold.e&&!fold.d[k]:r==='sub'?fold.e&&fold.d[k]:r==='smax'?!fold.s:r==='ssub'?fold.s:r==='imax'?!fold.i:r==='isub'?fold.i:true};
let visCols=[],visPos=[];
function computeVis(){visCols=D.columns.map((_,i)=>i).filter(shown);visPos=D.columns.map(()=>-1);visCols.forEach((c,p)=>{visPos[c]=p})}
// 列構成（fold）が変わったときだけ、表示列・見出し・行のキャッシュを作り直す。ほかの描画では見出しに触れない
function setFold(f){f();computeVis();rowCache.clear();try{localStorage.setItem(FK,JSON.stringify(fold))}catch(e){}
 if(sortCol>=0&&!shown(sortCol))sortCol=-1;buildHeader();render()}
// --- 多段見出し：表示中の列の祖先グループ（D.hpath、学位の内訳を開いたときは学位も）から colspan / rowspan を組む。先頭行ほど上に固定（行の高さは CSS で固定） ---
// 上段のグループ見出しは 28px、列見出し（最下段）は 44px。列見出しにボタンは置かない（列の説明は右上の i、並べ替えはクリック）。
const HH=28,GINFO={'募集':'配属先と、その応募枠。','日程':'全募集回のうち最も早い日。','企業情報':'配属先の企業情報。配属先の指定がない枠は採用元の値。'};
let startCols=new Set();
// 見出しの操作：クリック＝並べ替え（昇順→降順→解除）。マウスは重ねると列の説明（250ms）、タッチは長押し（500ms。長押しのあとは並べ替えない）。見出し内のボタン・セレクト上では出さない
function sortClick(i){if(sortCol!==i){sortCol=i;sortDir=1}else if(sortDir===1)sortDir=-1;else sortCol=-1;render()}
function headerEvents(th,i){let hov=0,lp=0,fired=false;
 const hoverOk=e=>e.pointerType==='mouse'&&matchMedia('(hover:hover)').matches,onCtl=t=>!!(t.closest&&t.closest(HCTL));
 const schedule=()=>{clearTimeout(hov);hov=setTimeout(()=>{if(th.isConnected&&!th.querySelector(HCTL.split(',').map(s=>s+':hover').join(',')))openPop(th,headerPop(i))},250)};
 th.addEventListener('pointerenter',e=>{if(hoverOk(e))schedule()});
 th.addEventListener('pointerover',e=>{if(!hoverOk(e))return; // ボタン・セレクトの上では出さない。そこからラベルへ戻れば、また250msで出す
  if(onCtl(e.target))clearTimeout(hov);else if(!(popAnchor===th&&!pop.hidden))schedule()});
 th.addEventListener('pointerleave',()=>clearTimeout(hov));
 th.addEventListener('pointerdown',e=>{if(e.pointerType==='mouse'||onCtl(e.target))return;fired=false;clearTimeout(lp);lp=setTimeout(()=>{fired=true;openPop(th,headerPop(i))},500)});
 ['pointerup','pointercancel','pointerleave'].forEach(t=>th.addEventListener(t,()=>clearTimeout(lp)));
 th.addEventListener('contextmenu',e=>{if(e.pointerType!=='mouse'||fired)e.preventDefault()});
 th.onclick=()=>{if(fired){fired=false;return}clearTimeout(hov);sortClick(i)}}
// 見出しは初期描画と fold の変更でだけ作る。ほかの描画では、変わる部分（並べ替えの表示・全開閉ボタン・学位セレクト）だけ更新する
function updateHeaderSort(){
 hd.querySelectorAll('th.ch').forEach(th=>{const on=+th.dataset.col===sortCol;
  th.classList.toggle('sorted',on);th.setAttribute('aria-sort',on?(sortDir>0?'ascending':'descending'):'none');th.dataset.dir=on?(sortDir>0?'asc':'desc'):'';
  th.querySelector('.sd').textContent=on?(sortDir>0?'↑':'↓'):'↕'})}
function updateExcludePastToggles(){hd.querySelectorAll('.gh-tgl').forEach(b=>fillExcludeToggle(b,'gh-tgl'))}
function updateAllToggle(){const b=hd.querySelector('.head-all-tog');if(b)fillAllToggle(b)}
function updateDegreeSelects(){hd.querySelectorAll('.degree-select').forEach(s=>{if(s.value!==view.degree)s.value=view.degree})}
const HCTL='.col-exp,.head-all-tog,.degree-select';
// 列の展開トグルは、列幅を増やさない場所に置く（初任給＝1行目のラベルの横、学士など＝2行目の単位の横、選考・業種＝2行目）。畳む操作は上段のグループ見出しの「畳む」（開く⇔閉じるが同じ場所で対称）
function colExpand(x){
 const m={smax:['選考を全10種の列に展開',()=>{fold.s=true}],max:['初任給を学位別の3列に展開',()=>{fold.e=true}],imax:['業種を1位〜3位の3列に展開',()=>{fold.i=true}]};
 let t=m[x.r];if(x.r==='deg'&&!fold.d[x.k])t=['内訳の列（基本給・固定残業代・その他）を表示',()=>{fold.d[x.k]=true}];
 if(!t)return null;
 const b=el('button',undefined,'col-exp');b.append(chev('right',13));b.addEventListener('keydown',e=>e.stopPropagation());b.type='button';b.title=t[0];b.setAttribute('aria-label',t[0]);b.setAttribute('aria-expanded','false');
 b.onclick=e=>{e.stopPropagation();setFold(t[1])};return b}
function buildHeader(){
 const info=D.columns.map((_,i)=>i).filter(shown).map(i=>{const [r,k]=D.fold[i];const path=[...D.hpath[i]];let label=D.headers[i];
  if(r==='deg'){label=D.columns[i].slice(0,2);if(fold.d[k]){path.push(label);label='月給'}}
  else if(r==='isub'){label=D.headers[i]}
  else if(r==='sub'){label=D.columns[i].slice(2);if(label==='固定残業代')label='固残'}
  return {i,path,label,r,k}});
 const H=1+Math.max(1,...info.map(x=>x.path.length)),rows=[...Array(H)].map(()=>el('tr'));
 const top=x=>x.path[0]||D.columns[x.i];startCols=new Set();
 info.forEach((x,j)=>{if(j>1&&top(x)!==top(info[j-1])&&info[j-1].i!==1)startCols.add(x.i)});
 for(let L=0;L<H;L++){let j=0;
  while(j<info.length){const x=info[j];
   if(x.path.length<L){j++;continue}
   if(x.path.length===L){const i=x.i,th=el('th',undefined,'ch c'+i+(startCols.has(i)?' gs':'')+(D.columns[i]==='採用元'?' pubc':'')+(numeric.has(D.columns[i])?' num':'')+(i===sortCol?' sorted':''));
    th.dataset.col=i;th.title=D.full[i];th.rowSpan=H-L;th.style.top=L*HH+'px';th.tabIndex=0;th.setAttribute('aria-sort',i===sortCol?(sortDir>0?'ascending':'descending'):'none');
    th.style.paddingTop=(HH*(H-1-L)+7)+'px'; // 複数段にまたがる列も、ラベル行は最下段の上端+7px。全列のラベル行が水平一直線に揃う
    const inner=el('div',undefined,'th-in'),t1=el('div',undefined,'t1');
    if(D.columns[i]==='配属先'){const w=el('span',undefined,'ct-h');w.append(allToggle());t1.append(w)} // 各行の開閉表示（.ct）の真上。社名の開始位置も揃う
    t1.append(el('span',x.label,'lb'),el('span',i===sortCol?(sortDir>0?'↑':'↓'):'↕','sd'));
    const exp=colExpand(x);
    if(exp&&x.r==='max')t1.append(exp); // 初任給：2行目は学位セレクト＋万円で広いので、狭い1行目のラベルの横に置く
    inner.append(t1);
    if(x.r==='max'){const u2=el('div',undefined,'unit');u2.append(degreeSelect('degree-select'),el('span','万円'));inner.append(u2)} // 2行目：単位の枠に学位切替
    else if(unitOf(i)||exp){const u2=el('div',undefined,'unit');if(unitOf(i))u2.append(el('span',unitOf(i)));if(exp)u2.append(exp);inner.append(u2)} // 単位の横（学士など）／単位のない列（選考・業種）は2行目
    th.append(inner);
    headerEvents(th,i);th.onkeydown=e=>{if(e.target===th&&(e.key==='Enter'||e.key===' ')){e.preventDefault();sortClick(i)}};
    rows[L].append(th);j++;continue}
   const key=x.path.slice(0,L+1).join('/');let n=1;
   while(j+n<info.length&&info[j+n].path.length>L&&info[j+n].path.slice(0,L+1).join('/')===key)n++;
   const name=x.path[L],fixed=info.slice(j,j+n).some(y=>y.i<2);
   const th=el('th',undefined,'gh'+(L===0?' g0':'')+(fixed?' gfix':'')+(startCols.has(x.i)?' gs':''));th.colSpan=n;th.style.top=L*HH+'px';
   const lab=el('span',undefined,'gl');lab.append(el('span',name));th.append(lab);
   const fo=name==='業種'?()=>{fold.i=false}:name==='選考'?()=>{fold.s=false}:name==='初任給'?()=>{fold.e=false}:DEGREE_NAMES.includes(name)?()=>{fold.d[DEGREE_NAMES.indexOf(name)]=false}:null;
   if(fo){const b=el('button',undefined,'gfold');b.append(chev('down',12),el('span','畳む'));b.type='button';
    b.title=name==='業種'?'業種を主な事業の1列に畳む':name==='初任給'?'初任給を1列に畳む':name==='選考'?'選考をまれな選考の1列に畳む':name+'の内訳の列を隠す';
    b.onclick=e=>{e.stopPropagation();setFold(fo)};lab.append(b)}
   else{th.title=GINFO[name]||'';th.onclick=()=>openPop(th,p=>columnPop(p,name,GINFO[name]||''))}
   if(name==='日程'){const t=excludeToggle('gh-tgl');t.id='exclude-past';lab.append(t)} // 締切済みの除外は日程にしか効かないので、日程の見出しに置く（右パネルの「募集回」にも同じ切替）
   rows[L].append(th);j+=n}}
 hd.replaceChildren(...rows)}
// --- 表示区分は Python が計算した差分を選ぶだけ。優先順位の判定はここには持たない ---
const VK='viewerDisplay',SHK='viewerShiftPrev';let view={previous:true,unofficial:true,shift:false,excludePast:false,degree:'学士'},shiftOn=false;
try{const s=JSON.parse(localStorage.getItem(VK));if(s){for(const k of ['previous','unofficial','shift','excludePast'])if(typeof s[k]==='boolean')view[k]=s[k];if([...DEGREE_NAMES,'最大'].includes(s.degree))view.degree=s.degree}
 else view.shift=localStorage.getItem(SHK)==='1'}catch(e){}
const shx=document.getElementById('shift'),prx=document.getElementById('previous'),unx=document.getElementById('unofficial');
const original={rows:D.rows,groups:D.groups,companies:D.companies};
function applyDegree(){const m=CI('初任給'),i=CI(view.degree+'初任給');D.rows.forEach(r=>{r[m]=view.degree==='最大'?r.maxCell:r[i]})}
function displayRows(){
 rowCache.clear();companyRows=new Map();
 const idx=selected?D.rows.indexOf(selected):-1,mode=Number(view.previous)+''+Number(view.unofficial),v=(D.variants||{})[mode]||{};
 D.rows=original.rows.map((r,i)=>Object.assign([...r],(v.rows||{})[i]||{}));
 D.groups=original.groups.map((g,i)=>Object.assign({},g,(v.groups||{})[i]||{}));
 D.companies=Object.fromEntries(Object.entries(original.companies).map(([k,c])=>[k,Object.assign({},c,(v.companies||{})[k]||{})]));
 {const m=CI('初任給');D.rows.forEach(r=>{r.maxCell=r[m]})} // 学位を切り替えても戻せるよう、学位の最大値のセルを持っておく
 applyDegree();
 selected=idx<0?null:D.rows[idx];shiftOn=view.previous&&view.shift;
 applyExcludePast(); // 日程の列は、締切済みの回を除いて選び直す（会社行の集約・並べ替え・右パネルのKPIは、この行の値から自動的にそろう）
 prx.checked=view.previous;unx.checked=view.unofficial;shx.checked=view.shift;document.getElementById('shift-wrap').hidden=!view.previous;
 syncTools()} // 検索用の文字列 hay は、検索するときに行ごとに1度だけ作る（hayOf）
const saveView=()=>{try{localStorage.setItem(VK,JSON.stringify(view))}catch(e){}};
function setView(f){f();saveView();displayRows();render()}
// 学位の切替は「初任給」の要約列1列だけが変わる。行・会社行・セルを作り直さず、その列の <td> だけ差し替える（学位別3列に展開中は要約列がないので、右パネルだけ）
function setDegree(d){
 view.degree=d;saveView();closePop();applyDegree();
 const m=CI('初任給');
 companyRows.forEach(cr=>{cr[m]=sameCell(cr[NC].members.map(x=>x[m]),columnDiff(m))});
 const pos=visPos[m];
 if(pos>=0)rowCache.forEach((tr,r)=>{tr.replaceChild(buildCell(r,m,tr),tr.cells[pos])});
 selectRow(selTr);updateDegreeSelects();renderPanel();
 if(sortCol===m)render()}
// --- 締切済みの除外：募集回ごとに、締切の終端日（end。前年度の回は日程+1年のとき end1）が今日より前なら対象外。日付のない回（未記載・未定・後日案内）は残す ---
// 全回が対象外になった行は消さず、日程の列（最初の募集開始・最初の締切）を「—」にする。1次が終わって2次が有効なら、日程は2次へ繰り上がる。
let todayStr='';
function todayIso(){const w=typeof window!=='undefined'?window.__VIEWER_TODAY__:'',t=w||D.today;if(t)return t;
 const d=new Date(),p=n=>String(n).padStart(2,'0');return d.getFullYear()+'-'+p(d.getMonth()+1)+'-'+p(d.getDate())}
function isPastWindow(w,today){const end=shiftOn&&w.end1?w.end1:w.end;return !!(end&&end<today)}
// 行 d の field（oc=開始日、dc=締切）のセルを、有効な回から選び直す。表のセルと同じ組（右パネルの回と別の組なら wfb）の回を使う
function activeDateCell(d,f){
 const fb=d.wfb&&d.wfb[f],ws=fb?fb.ws:d.windows,m=fb?fb.m:(d.wmarks||'');
 const cs=ws.filter(w=>!isPastWindow(w,todayStr)).map(w=>w[f]).filter(Boolean),dated=cs.filter(c=>c[1]!==null&&c[1]!==undefined);
 const key=c=>shiftOn&&c[2]?c[2][1]:c[1];
 if(dated.length){const c=dated.reduce((a,x)=>key(x)<key(a)?x:a);return [c[0],c[1],m,'','',c[2]||undefined]}
 if(cs.length)return ['後日案内',null,m,'',''];
 return ['—',null,'','','']}
function applyExcludePast(){
 todayStr=todayIso();
 if(!view.excludePast)return;
 const oc=CI('最初の募集開始'),dc=CI('最初の締切');
 D.rows.forEach(r=>{const d=r[NC];if(!d.windows||!d.windows.length)return; // 募集回が無い行は元のセルのまま
  if(oc>=0)r[oc]=activeDateCell(d,'oc');if(dc>=0)r[dc]=activeDateCell(d,'dc')})}
// --- 締切済みの除外ここまで ---
const SHT='前年度の日付を1年後ろにずらして表示';
const sv=c=>shiftOn&&c[5]?c[5]:null; // ずらした [表示文字列, ソートキー]（前年度由来の日付のみ）
const txt=c=>(sv(c)||c)[0];
function vnode(c){const s=sv(c);if(!s)return document.createTextNode(c[0]);const e=el('span',s[0],'sh');e.title=SHT;return e}
const text=r=>r.slice(0,NC).map(c=>txt(c)+' '+c[2]+' '+(c[3]||'')).join(' ').toLowerCase();
function key(c,i){if(c[0]==='—'||c[0]==='≠')return null; // 「≠」は「—」と同じ値なし（並べ替えでは昇順でも降順でも末尾）
 const s=sv(c)?sv(c)[1]:c[1];
 if(numeric.has(D.columns[i])){const n=typeof s==='number'?s:parseFloat(String(c[0]).replace(/,/g,''));return isNaN(n)?String(c[0]):n}
 if(typeof s==='number')return s;return String(s??c[0])}
function cmp(a,b){if(a===null&&b===null)return 0;if(a===null)return 1;if(b===null)return -1;
 if(typeof a==='number'&&typeof b==='number')return a-b;return String(a).localeCompare(String(b),'ja',{numeric:true})}
// --- 〃（規約は SALARY_KEYS の注釈）。表示だけの処理で、値・並べ替え・絞り込み・根拠ポップアップは元のセルのまま ---
function dittoSrc(r,i){const [ro,k]=D.fold[i];if((ro!=='deg'&&ro!=='sub')||k<1||r[i][0]==='—'||r[i][0]==='≠')return -1;
 const nm=D.columns[i].slice(2),c=r[i];
 for(let j=k-1;j>=0;j--){const jc=CI(DEGREE_NAMES[j]+nm);if(jc<0||!shown(jc)||r[jc][0]==='—')continue;
  const p=r[jc];return p[0]===c[0]&&(p[2]||'')===(c[2]||'')&&(p[3]||'')===(c[3]||'')&&(p[4]||'')===(c[4]||'')?jc:-1}
 return -1}
function render(){
 closePop();
 const available=D.rows.filter(r=>view.previous||(r[NC].slots||[r[NC].slot]).some(s=>!s.prev));
 const hits=available.filter(r=>(!query||hayOf(r).includes(query))&&(!industry||r[CI('業種')][0]===industry));
 let rows=groupRows(hits); // 絞り込み → まとめる → 並べ替え（表に出ている行そのもの）→ 隣接セルの結合（applySpans）
 if(sortCol>=0){const k=rows.map(r=>[r,key(r[sortCol],sortCol)]);
  k.sort((x,y)=>{if(x[1]===null||y[1]===null)return cmp(x[1],y[1]);return sortDir*cmp(x[1],y[1])});rows=k.map(x=>x[0])}
 markRows(rows);updateHeaderSort();updateAllToggle();updateDegreeSelects();updateExcludePastToggles(); // 全開閉ボタンは会社の開閉状態（groupKeys）を見るので、まとめたあとに合わせる
 if(selected&&!rows.includes(selected))selected=homeOf.get(selected)||null;
 if(!narrow()&&rows.length&&!selected)selected=rows[0];
 const trs=rows.map(r=>{let tr=rowCache.get(r);if(!tr){tr=buildRow(r);rowCache.set(r,tr)}return tr});
 applySpans(rows);
 patchTbody(trs);selectRow(selected?rowCache.get(selected):null);
 renderPanel();
 showCount(tally(hits),tally(available),!!(query||industry));
}
const hayOf=r=>r.hay??(r.hay=text(r));
// tbody の差分パッチ：残る行のノードには触れず、不要な行を外し、順序や位置が変わる行・新しい行だけを insertBefore する。
// 変える行が多い（並べ替えなど）ときは、挿入の繰り返しより一括の置き換えのほうが速いのでそちらにする。
function patchTbody(next){
 const keep=new Set(next),cur=[...tb.children],live=cur.filter(c=>keep.has(c)),moved=new Set(),ops=[];
 cur.forEach(c=>{if(!keep.has(c))tb.removeChild(c)});
 let q=0;
 for(const tr of next){while(q<live.length&&moved.has(live[q]))q++;
  const ref=live[q]||null;if(ref===tr)q++;else{ops.push([tr,ref]);moved.add(tr)}}
 if(ops.length>40&&ops.length>next.length/2){tb.replaceChildren(...next);return}
 ops.forEach(([tr,ref])=>tb.insertBefore(tr,ref))}
// 件数のピル：絞り込みなしは「188社・662枠」、絞り込み中は「12社 / 188社」（枠数はツールチップ）
function tally(list){return {c:new Set(list.map(r=>r[NC].p||r[0][3]||r[0][0])).size,s:list.length}} // 社＝配属先の数、枠＝表の行数（同じ内容の枠は1行にまとまっている）
function showCount(hit,all,filtered){
 info.textContent=filtered?`${hit.c}社 / ${all.c}社`:`${all.c}社・${all.s}枠`;
 info.title=filtered?`${hit.s}枠 / ${all.s}枠`:''}
function buildRow(r){
 const tr=document.createElement('tr');tr.glyph=glyphOf.get(r)||''; // 配属先セルの開閉の記号（空なら開閉できない行）。変わったら groupRows がノードを捨てる
 tr.row=r;
 tr.onclick=e=>{const td=e.target.closest('td');closePop();
  // 結合した配属先セルは先頭の行のセル。その上のクリックは、ポインターの高さにある行を選ぶ（開閉は .ct ボタンだけ）
  const at=td&&td.rowSpan>1?rowAt(e):null,row=at&&at.row?at.row:r,sel=at&&at.row?at:tr;
  selected=row;selCol=td?+td.dataset.col:-1;selectRow(sel);renderPanel();
  panelTop();
  if(narrow()){openSheet();return} // スマホは行をタップすると下からパネルがせり上がる（根拠はパネルの項目から開く）
  if(selTd&&cellDetail(row,selCol))openPop(td&&td.rowSpan>1?td:selTd,cellPop(row,selCol))};
 visCols.forEach(i=>tr.appendChild(buildCell(r,i,tr))); // 表示中の列のセルだけ作る
 return tr;
}
function buildCell(r,i,tr){const c=r[i],td=document.createElement('td');td.dataset.col=i;
  td.className='c'+i+(startCols.has(i)?' gs':'')+(D.columns[i]==='採用元'?' pubc':'')+(numeric.has(D.columns[i])?' num':'')+(c[0]==='—'||c[0]===NE?' na':'')+((c[2]||'').includes('前')?' pv':'')+(c[6]==='range'?' range':'');
  const dj=dittoSrc(r,i);
  if(dj>=0){td.classList.remove('pv');td.classList.add('dit');td.append(el('span','〃','dit'));
   const words=[...(c[2]||'')].map(m=>MK[m][1]).join('・');
   td.title=[D.columns[dj].slice(0,2)+'と同額（'+(c[3]||txt(c)+unitOf(i))+'）',words].filter(Boolean).join('\n');return td}
  if(c[4])td.append(el('span',c[4],'pre'));
  const mk=c[2]||'',vn=vnode(c);
  if(mk){const w=el('span',undefined,['mk',...[...mk].map(m=>MK[m][0])].join(' '));w.append(vn);
   if(mk.includes('+'))w.append(el('span','+','mk-m-dot'));td.append(w)}else td.append(vn);
  if(c[6]==='more')td.append(el('span','〜','approx'));
  const words=[...mk].map(m=>MK[m][1]).join('・'),base=(i<2||c[3])?(c[3]||txt(c)):'';
  const hint=i===0?groupSlot(td,r,tr.glyph):'';
  if(base||words||hint)td.title=[hint,base,words].filter(Boolean).join('\n');
 return td}
// --- 会社ごとの収納・展開 ---------------------------------------------------
// 同じ配属先（d.p）の、条件に合うメンバー行が2行以上ある配属先は、既存の行と同じ形の「会社行」1行に収納できる（既定は収納）。
// 収納中は会社行の配属先セルのクリックで展開（セルに ▸ と枠数 N。N=メンバー行数）し、展開中は会社行を出さず、隣り合う同じ配属先のセルを結合して、どのセル（▾）のクリックでも配属先全体を収納する。
// 会社行のセルは、メンバーの表示がすべて同じならその値。違えば列の種類で、数値は 最小–最大（並べ替えは良い側の値）、日付は最も早い日＋〜、選考は記号の和集合、それ以外は ≠（名前の列は名前を連結）。ポップアップは各メンバーの既存ブロックを並べて作る。
const NE='≠',OPEN='−',OK='viewerAssignOpen';let opened=new Set(),companyRows=new Map(),groupKeys=[],homeOf=new Map(),glyphOf=new Map(),openRows=new Set();
try{const s=JSON.parse(localStorage.getItem(OK));if(Array.isArray(s))opened=new Set(s.filter(x=>typeof x==='string'))}catch(e){}
function setOpen(f){f();try{localStorage.setItem(OK,JSON.stringify([...opened]))}catch(e){}render()}
// 値で重複を除く。同じ参照・同じ文字列は JSON にせず Set で落とし、残りが2つ以上のときだけ JSON で比べる
const uniq=xs=>{const refs=[...new Set(xs)];return refs.length<2?refs:[...new Map(refs.map(x=>[JSON.stringify(x),x])).values()]};
// 名前の列の連結（応募枠・採用元・配属先）。統合行と同じ規則（build_viewer.py の name_list_cell。区切り・上限・文言は D.name_list、単位だけ列ごと）
function nameList(items,unit,sort,marks=''){ // items: [[表示名, 正式名]]
 const L=D.name_list,sh=items.map(x=>x[0]);
 return [sh.length<=L.limit?sh.join(L.sep):L.more.replace('{first}',()=>sh[0]).replace('{n}',()=>sh.length-1).replace('{unit}',()=>unit),sort,marks,
  items.map(([s,f])=>s===f?f:s+'（'+f+'）').join('\n')]}
// 同じ列のメンバーのセル。表示（文字・前置・全文・ずらし）がすべて同じならその値（印は和集合）、違えば onDiff（既定は ≠ と、全文欄に値の一覧）
const shownOf=c=>(c[4]?c[4]+' ':'')+txt(c)+(c[3]&&c[3]!==txt(c)?'（'+c[3]+'）':'');
const listAll=cs=>[...new Set(cs.map(shownOf))].join('／');
const neCell=cs=>[NE,null,'',listAll(cs)];
function sameCell(cs,onDiff){
 const f=cs[0],same=cs.every(c=>txt(c)===txt(f)&&(c[3]||'')===(f[3]||'')&&(c[4]||'')===(f[4]||'')&&!sv(c)===!sv(f));
 if(same){const c=[...f];c[2]=[...'前非+'].filter(m=>cs.some(x=>(x[2]||'').includes(m))).join('');return c}
 return onDiff?onDiff(cs):neCell(cs)}
// 違うときの列の種類ごとの表示。kind は c[6]：range=最小–最大（.range）、more=値のほかに違う値・値なしの枠がある（〜を添える）
const cellOf=(text,key,marks,tip,kind)=>{const c=[text,key,marks,tip];if(kind)c.push('',undefined,kind);return c};
const LOW_BEST=new Set(['月残業','3年離職率']),DATE_COLS=new Set(['最初の募集開始','最初の締切']),RARE_ORDER=['G','集','ケ','課','研','コ'];
function rangeCell(cs,low){ // 有効な数値（c[1]が数値）の最小〜最大。並べ替えのキーは、月残業・3年離職率は最小値、それ以外は最大値
 const ds=cs.filter(c=>typeof c[1]==='number');if(!ds.length)return neCell(cs);
 const lo=ds.reduce((a,c)=>c[1]<a[1]?c:a),hi=ds.reduce((a,c)=>c[1]>a[1]?c:a),spread=lo[1]!==hi[1];
 return cellOf(spread?lo[0]+'–'+hi[0]:lo[0],(low?lo:hi)[1],'',listAll(cs),spread?'range':ds.length<cs.length?'more':'')}
function earliestCell(cs){ // 最も早い日付（前年度の日付は +1年 の設定に従う）。違う日付・日付のない枠があれば 〜 を添える
 const k=c=>{const s=sv(c)?sv(c)[1]:c[1];return typeof s==='string'&&s&&c[0]!=='—'?s:null};
 const ds=cs.filter(c=>k(c)!==null);if(!ds.length)return neCell(cs);
 const first=ds.reduce((a,c)=>k(c)<k(a)?c:a),c=[...first];
 c[3]=listAll(cs);if(ds.length<cs.length||ds.some(x=>k(x)!==k(first)))c[6]='more';return c}
function selectionUnion(cs){ // まれな選考の記号（G 集 …）の和集合
 const tip=new Map(),marks=new Set();
 cs.forEach(c=>{const g=String(c[0]).split(' ').filter(Boolean),l=String(c[3]||'').split('・');g.forEach((x,j)=>tip.set(x,l[j]||x));[...(c[2]||'')].forEach(m=>marks.add(m))});
 const gs=[...RARE_ORDER.filter(g=>tip.has(g)),...[...tip.keys()].filter(g=>!RARE_ORDER.includes(g))];
 return [gs.join(' '),gs.length,[...'前非+'].filter(m=>marks.has(m)).join(''),gs.map(g=>tip.get(g)).join('・')]}
// 応募枠セル。同名の枠は1つにして連結する
function slotCell(slots,sort){
 const vis=visSlots(slots),use=[...new Map((vis.length?vis:slots).map(s=>[s.name,s])).values()];
 return nameList(use.map(s=>[s.cell[0],s.name]),'枠',sort,use.every(s=>s.prev)?'前':'')}
// 名前の列（配属先・採用元）で値が違うとき：同じ正式名は1つにして、連結する
const namesCell=cs=>nameList([...new Map(cs.map(c=>[c[3]||c[0],[c[0],c[3]||c[0]]])).values()],'社',cs[0][1]);
function columnDiff(i){const col=D.columns[i];
 if(i===0||i===NC-1)return namesCell;
 if(numeric.has(col))return cs=>rangeCell(cs,LOW_BEST.has(col));
 if(DATE_COLS.has(col))return earliestCell;
 if(col==='選考')return selectionUnion;
 return undefined}
function companyRow(ms){
 const ds=ms.map(m=>m[NC]),slots=ms.flatMap(m=>m[NC].slots||[{...m[NC].slot,cell:m[1]}]),procs=uniq(ds.map(x=>x.process)),
  cells=ms[0].slice(0,NC).map((_,i)=>i===1?slotCell(slots,ms[0][1][1]):sameCell(ms.map(m=>m[i]),columnDiff(i))),
  title=ms[0][0][3]||ms[0][0][0],pubs=[...new Set(ms.map(m=>m[NC-1][3]||m[NC-1][0]))].filter(x=>x!==title);
 return [...cells,{p:ds[0].p,members:ms,slots,title:[title,...new Set(visSlots(slots).map(s=>s.name))],...(pubs.length?{pub:pubs.join('、')}:{}),
  process:procs.length===1?procs[0]:null,mixed:procs.length>1,process_notes:uniq(ds.flatMap(x=>x.process_notes||[])),
  windows:uniq(ds.flatMap(x=>x.windows||[])),wmarks:uniq(ds.map(x=>x.wmarks||'')).length===1?(ds[0].wmarks||''):''}]}
// 絞り込み後の行（元の順）を、配属先ごとにまとめる。収納中は会社行1行、展開中はメンバー行（openRows）。まとまりの位置は最初のメンバーの位置、メンバーは元の順。
// 並べ替えはこのあとで、出てきた行（会社行・メンバー行）そのものを並べる。会社行はメンバーが同じなら同じ行オブジェクトを返す（行キャッシュを生かす）。使わなくなった会社行のノードは捨てる。
function groupRows(rows){
 const by=new Map(),live=new Map(),out=[];groupKeys=[];homeOf=new Map();glyphOf=new Map();openRows=new Set();
 rows.forEach(r=>{const k=r[NC].p;if(!by.has(k))by.set(k,[]);by.get(k).push(r)});
 by.forEach((ms,k)=>{
  if(ms.length<2){out.push(...ms);return}
  let cr=companyRows.get(k);
  if(!cr||cr[NC].members.length!==ms.length||cr[NC].members.some((m,j)=>m!==ms[j]))cr=companyRow(ms);
  live.set(k,cr);groupKeys.push(k);
  if(opened.has(k)){ms.forEach(m=>openRows.add(m));out.push(...ms)}
  else{glyphOf.set(cr,'+'+ms.length);ms.forEach(m=>homeOf.set(m,cr));out.push(cr)}});
 companyRows.forEach((cr,k)=>{if(live.get(k)!==cr)rowCache.delete(cr)});
 companyRows=live;return out}
// 並べ替え後の表で、展開中の配属先の行が上下に隣り合うまとまりごとに、先頭の行（結合した配属先セルの持ち主）に開閉の記号（−＝展開中）を付ける。
// 会社行を選んだまま展開したときの選択先（homeOf）は、並べ替え後の表で最初に出るメンバー行。記号が変わった行のノードはキャッシュから捨てる。
function markRows(rows){
 rows.forEach((r,i)=>{if(!openRows.has(r))return;const p=r[NC].p;
  if(i===0||rows[i-1][NC].p!==p)glyphOf.set(r,OPEN);
  const cr=companyRows.get(p);if(!homeOf.has(cr))homeOf.set(cr,r)});
 rows.forEach(r=>{const tr=rowCache.get(r);if(tr&&tr.glyph!==(glyphOf.get(r)||''))rowCache.delete(r)})}
// 配属先セルの先頭の場所。開閉できる行（収納中の会社行・展開中の先頭のメンバー行）には、開閉のボタン .ct（▸ と枠数＝収納中 / ▾＝展開中）を置く。開閉するのはこのボタン（クリック・Enter・Space）だけで、社名のクリックはほかのセルと同じ（行を選んで右パネルに詳細を出す）。
// 開閉できない行には同じ幅の空き .ct0 を置く（社名の位置をそろえる）。戻り値はセルの title に添える説明（ボタン側の title に移したので空）。
function groupSlot(td,r,g){
 if(!g){td.prepend(el('span',undefined,'ct0'));return ''}
 const open=g===OPEN,ct=el('button',undefined,'ct'),hint=open?'この配属先の枠を会社行に収納':'この配属先の'+r[NC].members.length+'行を展開';
 ct.type='button';ct.append(chev(open?'down':'right',13,'ct-i'));if(!open)ct.append(el('span',g.slice(1),'ct-n'));
 ct.title=hint;ct.setAttribute('aria-label',hint);ct.setAttribute('aria-expanded',String(open));
 ct.onclick=e=>{e.stopPropagation();closePop();toggleGroup(r,e.detail===0)}; // detail===0 はキーボード（Enter・Space）による click
 td.prepend(ct);return ''}
// 開閉と同時にその行を選ぶ。収納中の会社行を選べば展開で最初に出るメンバー行へ、結合したセル（のまとまりの先頭の行）を選べば収納で会社行へ移る（homeOf）。
// キーボードで開閉したときだけ（マウスでは focus() の同期レイアウトを避ける）、描き直しで失われるフォーカスを、同じ配属先の開閉ボタンへ戻す。
function toggleGroup(r,fromKey){const k=r[NC].p;selected=r;selCol=-1;setOpen(()=>{opened.has(k)?opened.delete(k):opened.add(k)});
 panelTop();
 const td=fromKey&&selected&&rowCache.get(selected)&&rowCache.get(selected).cells[0],bt=td&&td.querySelector&&td.querySelector('.ct');if(bt&&bt.focus)bt.focus()}
// 「配属先」見出しの全開閉ボタン（表示中の配属先が対象。各行の開閉表示 .ct の真上）。▸=全展開、▾=全収納。見出しは描画のたびに作り直すので、状態はそのとき合わせる
function fillAllToggle(b){const all=groupKeys.length>0&&groupKeys.every(k=>opened.has(k)),t=all?'表示中の配属先をすべて会社行に収納':'表示中の配属先をすべて展開';
 b.replaceChildren(chev(all?'down':'right',13));b.dataset.dir=all?'down':'right';b.title=t;b.setAttribute('aria-label',t);
 b.onclick=e=>{e.stopPropagation();setOpen(()=>{groupKeys.forEach(k=>all?opened.delete(k):opened.add(k))})};
 b.setAttribute('aria-expanded',String(all));b.disabled=!groupKeys.length;return b}
function allToggle(){const b=el('button',undefined,'head-all-tog');b.type='button';b.addEventListener('keydown',e=>e.stopPropagation());return fillAllToggle(b)}
// 展開中の配属先はメンバー行が続くので、配属先セルを1つに結合する（先頭の行のセルが rowSpan で下へ伸び、残りの行のセルは隠す。セルの数・列番号は変えない）。
// 隣の行は並べ替え・絞り込みで変わるので、描画のたびに表示中の行の隣を見て全部付け直す（キャッシュしたノードに古い結合を残さない）。会社行と1行だけの配属先は1行1セル。
function applySpans(rows){
 for(let i=0;i<rows.length;){
  const d=rows[i][NC];let n=1;
  if(!d.members)while(i+n<rows.length&&!rows[i+n][NC].members&&rows[i+n][NC].p===d.p)n++;
  for(let j=0;j<n;j++){const td=rowCache.get(rows[i+j]).cells[0],span=j?1:n,hide=j>0;
   if(td.rowSpan!==span)td.rowSpan=span;if(td.hidden!==hide)td.hidden=hide}
  i+=n}}
// 会社行のポップアップ。メンバーごとの既存ブロックを、中身が同じものは1つにまとめ、見出しに該当する枠を並べる。
function companyBlocks(r,i){
 const g=new Map();
 r[NC].members.forEach(m=>{const slots=slotsOf(m).map(s=>s.name+(s.year?'（'+slotYear(s,s.year)+'）':''));
  metricBlocks(m,i).forEach(b=>{const {heading,collapsed,...body}=b,k=JSON.stringify(body);
   if(!g.has(k))g.set(k,{b,slots:[],closed:true});
   const e=g.get(k);e.slots.push(...slots);e.closed=e.closed&&!!collapsed})});
 return [...g.values()].map(e=>({...e.b,collapsed:e.closed,
  heading:(e.b.heading?e.b.name+'：'+e.b.shown+'　':'')+'応募枠：'+[...new Set(e.slots)].join('、')})).sort((a,b)=>a.collapsed-b.collapsed)}
// --- 会社ごとの収納・展開ここまで ---
function cellDetail(r,i){const d=r[NC];
 if(d.members&&i!==1){const ds=d.members.map(m=>cellDetail(m,i)).filter(Boolean);return ds.length?ds:null} // 会社行：メンバーのどれかに根拠があれば開く
 if(i===1)return d.slots||d.slot;
 if(D.columns[i]==='初任給'&&view.degree!=='最大')i=CI(view.degree+'初任給');
 if(D.fold[i][0]==='ssub'){ // 選考の各列は「選考」列の候補・注記から、その選考の分だけ取り出す（別データは持たない）
  const all=(D.groups[d.g]||{})[CI('選考')];if(!all)return null;const l=D.columns[i];
  const c=all[0].filter(x=>x[5]===l),n=all[1].filter(x=>x[0].startsWith(l+' '));return c.length||n.length?[c,n]:null}
 return (D.groups[d.g]||{})[i]||((d.p&&D.companies[d.p])||{})[i]||null}
function safeUrl(u){try{const x=new URL(u);return x.protocol==='http:'||x.protocol==='https:'?x:null}catch(e){return null}}
// --- ポップアップ（セルの根拠・列の説明）。anchor の近くに出し、画面からはみ出さない。
// マウスでは、アンカーとポップアップの両方からカーソルが外れて250ms たつと閉じる（どちらかに入っている間は閉じない。出典リンクへ移れる）。
// タッチ・スマホ幅では離脱では閉じない。外側のクリック・Esc・右上の × では、どの環境でもすぐ閉じる ---
let popAnchor=null,leaveTimer=0;
function cancelLeave(){clearTimeout(leaveTimer);leaveTimer=0}
function leaveClose(e){if(e.pointerType!=='mouse'||narrow())return;
 cancelLeave();leaveTimer=setTimeout(closePop,250)}
function enterKeep(e){if(e.pointerType==='mouse')cancelLeave()}
pop.addEventListener('pointerleave',leaveClose);pop.addEventListener('pointerenter',enterKeep);
function openPop(anchor,build){
 cancelLeave();
 if(popAnchor){popAnchor.removeEventListener('pointerleave',leaveClose);popAnchor.removeEventListener('pointerenter',enterKeep)}
 popAnchor=anchor;anchor.addEventListener('pointerleave',leaveClose);anchor.addEventListener('pointerenter',enterKeep);
 pop.replaceChildren();const body=el('div',undefined,'pb');pop.append(body);build(body);
 pop.hidden=false;measureNotes();placePop()}
// 本文のスクロールは独立。表・ページが動いたらアンカーに追従し、アンカーが見えなくなれば（表の外へスクロールされた・描き直された）閉じる。
function placePop(){
 if(pop.hidden||!popAnchor)return;
 if(!popAnchor.isConnected){closePop();return}
 const a=popAnchor.getBoundingClientRect(),wrap=popAnchor.closest('.wrap'),v={left:0,top:0,right:innerWidth,bottom:innerHeight};
 const b=wrap?wrap.getBoundingClientRect():v;
 if(a.bottom<=Math.max(0,b.top)||a.top>=Math.min(innerHeight,b.bottom)||a.right<=Math.max(0,b.left)||a.left>=Math.min(innerWidth,b.right)){closePop();return}
 if(narrow()){pop.style.left=pop.style.top='';return}
 const w=pop.offsetWidth,h=pop.offsetHeight,g=8;
 let top=a.bottom+4;if(top+h>innerHeight-g)top=a.top-h-4>=g?a.top-h-4:innerHeight-h-g;
 pop.style.left=Math.max(g,Math.min(a.left,innerWidth-w-g))+'px';pop.style.top=Math.max(g,Math.min(top,innerHeight-h-g))+'px'}
function closePop(){cancelLeave();pop.hidden=true;pop.replaceChildren();
 if(popAnchor){popAnchor.removeEventListener('pointerleave',leaveClose);popAnchor.removeEventListener('pointerenter',enterKeep);popAnchor=null}}
function popHead(p,title,context='',definition=[]){const h=el('div',undefined,'ph'),t=el('div',undefined,'pt');
 if(context)t.append(el('div',context,'context'));const row=el('div',undefined,'title-row'),metric=el('div',title);metric.id='pop-title';row.append(metric);t.append(row);pop.setAttribute('aria-labelledby',metric.id);
 if(definition.length){const d=el('div',undefined,'def'),toggle=el('button','定義 ▸','def-toggle');d.id='pop-definition';d.hidden=true;toggle.type='button';toggle.setAttribute('aria-controls',d.id);toggle.setAttribute('aria-expanded','false');
  toggle.onclick=()=>{d.hidden=!d.hidden;toggle.textContent=d.hidden?'定義 ▸':'定義 ▴';toggle.setAttribute('aria-expanded',String(!d.hidden));placePop()};
  definition.forEach(v=>d.append(el('p',v)));row.append(toggle);t.append(d)}
 const x=el('button','×','x');x.type='button';x.title='閉じる';x.setAttribute('aria-label','閉じる');x.onclick=closePop;h.append(t,x);p.before(h)}
// 列ラベル・グループ見出しには値がないので、記録の欄は出さず列の説明だけを出す
function columnPop(p,title,short,definition=[]){popHead(p,title,'',definition);p.append(el('p',short,'col-desc'))}
function headerPop(i){return p=>columnPop(p,D.full[i],D.desc[i].short,D.desc[i].definition)}
const SOURCE_WORDS={'公':'公式','非':'非公式','?':'不明'},SELECTION_WORDS={'工程':'選考工程','ES':'ES提出','Web':'Webテスト','筆記':'筆記試験','課題':'記述課題','GD':'グループディスカッション','集団面接':'集団面接','ケース':'ケース面接','面接':'面接','研究発表':'研究発表','コーディング':'コーディング課題'};
const contextOf=r=>r[0][0]+' ・ '+r[1][0];
const gradYear=y=>String(y).slice(-2)+'卒';
const slotYear=(s,y)=>gradYear(y)+(y===s.ry-1?'・前年度':'');
const visSlots=ss=>ss.filter(s=>view.previous!==false||!s.prev),slotsOf=r=>visSlots(r[NC].slots||[r[NC].slot]);
function targetOf(r,y){const ry=r[NC].slot.ry;return y===1?gradYear(ry):y===2?gradYear(ry-1)+'・前年度':''}
function sourceLink(raw){const u=raw&&safeUrl(raw);if(!u)return el('span',raw||'記載なし');
 const a=el('a',undefined,'src');a.append(el('span',u.hostname.replace(/^www\./,''),'src-host'),el('span','↗','src-arrow'));a.href=u.href;a.target='_blank';a.rel='noopener noreferrer';a.title=u.href;return a}
function money(v){return v===null||v===undefined?'記載なし':(v/10000).toFixed(1)+' 万円/月'}
// DOM描画はこの関数だけ。セル・選考・応募枠・右パネルは同じブロックモデルを渡す。
function renderMetricBlock(p,b){
 const block=el(b.collapsed?'details':'section',undefined,'metric-block');
 const caption=typeof b.heading==='string'?b.heading:b.name+'：'+b.shown+(b.merged&&b.target?'（'+b.target+'）':''); // 会社行のブロックは見出しの文面ごと渡される
 if(b.collapsed)block.append(el('summary',caption));
 else if(b.heading)block.append(el('h3',caption));
 p.append(block);
 // 統合行の枠は見出しが枠名を示し、セルは連結名なので「表示中」を出さない
 if(!b.merged){const line=el('div','表示中：'+b.shown,'displayed');line.append(el('span',b.target,'target'));block.append(line)}
 if(b.extra)block.append(el('div',b.extra,'record-extra'));
 const table=el('table',undefined,'record-table'),thead=el('thead'),head=el('tr');
 ['値','対象','種類','出典'].forEach(t=>head.append(el('th',t)));thead.append(head);table.append(thead);let body=el('tbody');table.append(body);block.append(table);
 b.records.forEach((record,j)=>{
  if(j===5){const d=el('details',undefined,'records');d.append(el('summary','ほか '+(b.records.length-5)+'件 ▸'));
   const rest=table.cloneNode(false);rest.append(thead.cloneNode(true));body=el('tbody');rest.append(body);d.append(rest);block.append(d)}
  const tr=el('tr',undefined,record.chosen?'chosen':record.past?'past':''),v=el('td'),line=el('div');if(record.chosen)line.append(el('span','✓ ','chk-mark'));line.append(record.value);v.append(line);
  if(record.extra.length)v.append(el('div',record.extra.join('・'),'record-extra'));
  tr.append(v,el('td',record.target||'—'),el('td',record.kind));const source=el('td');source.append(sourceLink(record.url));tr.append(source);body.append(tr)});
 if(!b.records.length){const tr=el('tr'),td=el('td','—（記録なし）');td.colSpan=4;tr.append(td);body.append(tr)}
 if(b.notes.length){b.notes.forEach(n=>{const memo=el('section',undefined,'memo');
  if(n[0])memo.append(el('div',n[0],'memo-title'));memo.append(el('div',n[1],'note'));block.append(memo)})}
 return block}
// 幅が確定している可視メモだけを実測する。閉じたブロックは toggle 後に測定する。
function measureNotes(){
 pop.querySelectorAll('.metric-block .note').forEach(note=>{
  const width=note.getBoundingClientRect().width;if(!width||note.dataset.measuredWidth===String(width))return;
  note.dataset.measuredWidth=String(width);const expanded=note.dataset.expanded==='true';note.classList.remove('clamped');
  const long=note.getBoundingClientRect().height>parseFloat(getComputedStyle(note).lineHeight)*2+1;
  let toggle=note.parentElement.querySelector('.note-toggle');
  if(!long){if(toggle)toggle.remove();return}
  if(!toggle){toggle=el('button',undefined,'note-toggle');toggle.type='button';note.after(toggle);
   toggle.onclick=()=>{note.dataset.expanded=String(note.dataset.expanded!=='true');update();placePop()}}
  function update(){const open=note.dataset.expanded==='true';note.classList.toggle('clamped',!open);toggle.textContent=open?'閉じる ▴':'続き ▸';toggle.setAttribute('aria-expanded',String(open))}
  note.dataset.expanded=String(expanded);update()})}
function selectionTypes(r,i){if(D.fold[i][0]==='ssub')return [D.columns[i]];
 return D.columns.filter((n,j)=>D.fold[j][0]==='ssub'&&r[j][0]==='○'&&['GD','集団面接','ケース','課題','研究発表','コーディング'].includes(n))}
// i<0 は列を持たない項目（事業概要・枠の違い）。表示セルは cell で渡す。
function metricBlockData(r,i,cd,name=D.columns[i],cell=r[i]){
 const col=D.columns[i]||'',cs=cd[0],salary=col==='初任給'||/^(学士|修士|博士)/.test(col),mainSalary=salary&&col.endsWith('初任給');
 // 締切済みの除外中の日程の列: 記録は、属する募集回が終わっていれば「終了」。採用（chosen）は、表に出ている有効な回の記録
 const excl=!!view.excludePast&&DATE_COLS.has(col),past=cs.map(c=>excl&&isPastWindow(c[7]||{},todayStr));
 const pick=excl?cs.findIndex((c,k)=>!past[k]&&(shiftOn&&c[6]?c[6]:(c[7]||{}).sourced_date)===txt(cell)):cs.findIndex(c=>c[4]),chosen=cs[pick];
 const unit=salary?'万円/月':i<0?'':unitOf(i),noteLabel=n=>n.replace(/前年度/g,gradYear(r[NC].slot.ry-1)+'・前年度について').replace(/今年度/g,gradYear(r[NC].slot.ry)+'について').replace(/^企業情報$/,'企業情報について');
 const records=cs.map((c,k)=>{const m=c[7]||{},extra=[];if(past[k])extra.push('終了（締切済み）');
  // 給与の内訳は、基本給・固定残業代・時間のどれかに値があるときだけ（すべて「記載なし」の行は出さない）
  if(m.salary_kind&&[m.base_salary_yen,m.fixed_overtime_yen,m.fixed_overtime_hours].some(x=>x!==null&&x!==undefined)){extra.push((m.salary_kind==='base_only'?'基本給のみ・':'')+'基本給 '+money(m.base_salary_yen));extra.push('固定残業代 '+money(m.fixed_overtime_yen)+(m.fixed_overtime_hours==null?'（時間：記載なし）':'（'+m.fixed_overtime_hours+'時間）'))}
  if(m.sourced_date){extra.push('募集回：'+(c[5]||'記載なし'));if(m.retrieval)extra.push(m.retrieval)}
  let value=m.sourced_date||c[0];if(mainSalary&&m.salary_kind)value=money(m.monthly_total_yen??m.base_salary_yen);
  else if(value==='○'||value==='×')value=value==='○'?'あり':'なし';
  else if(unit&&value!=='—'&&!value.includes('万円'))value+=' '+unit;
  return {value,target:targetOf(r,c[1]),kind:SOURCE_WORDS[c[2]]||'不明',url:c[3]>=0?D.urls[c[3]]:'',chosen:excl?k===pick:!!c[4],past:past[k],extra}});
 let shown=cell[0]==='—'?(excl&&cs.length?'—（すべて締切済み）':'—（記録なし）'):txt(cell);if(shown==='○'||shown==='×')shown=shown==='○'?'あり':'なし';
 else if(unit&&cell[0]!=='—')shown+=' '+unit;
 if(sv(cell))shown='予想 '+txt(cell)+'（'+((chosen&&chosen[7]||{}).sourced_date||cell[0])+' を+1年・未確定）';
 if(salary){const degree=(chosen&&chosen[7]||{}).degree||(col==='初任給'?view.degree:col.slice(0,2));
  name=(col==='初任給'?'初任給':col.slice(2))+'（'+degree+'）'}
 return {name,shown,target:chosen?targetOf(r,chosen[1]):'',records,notes:cd[1].map(n=>[noteLabel(n[0]),D.notes[n[1]]])}}
// セル種別の差はデータの組み立てだけ。専用の描画・表・カードは持たない。
function metricBlocks(r,i){
 if(r[NC].members&&i!==1)return companyBlocks(r,i);
 if(i===1){const slots=slotsOf(r);
  return slots.flatMap(s=>{const yearLabel=y=>slotYear(s,y);
   const picked=s.src.findIndex(x=>x[0]===s.year&&(x[2]||{}).source_kind==='official'),chosen=picked>=0?picked:s.src.findIndex(x=>x[0]===s.year);
   const block={name:'応募枠',shown:r[NC].slots?s.name:r[1][0]||'—（記録なし）',heading:slots.length>1,merged:slots.length>1,target:s.year?yearLabel(s.year):'',
    extra:'配属先：'+[s.assign,...s.others].filter(Boolean).join('、'),
    records:s.src.map((x,j)=>({value:s.name,target:yearLabel(x[0]),kind:({'official':'公式','unofficial':'非公式'}[(x[2]||{}).source_kind]||'不明'),url:x[1],chosen:j===chosen,extra:[]})),
    notes:s.note?[['応募枠の収録について',s.note]]:[]},distinction=slotDistinctionBlock(s,slots.length>1);
   return distinction?[block,distinction]:[block]})}
 if(D.columns[i]==='選考'||D.fold[i][0]==='ssub'){
  const cd=(D.groups[r[NC].g]||{})[CI('選考')]||[[],[]],focus=selectionTypes(r,i),names=['工程',...D.columns.filter((_,j)=>D.fold[j][0]==='ssub')];
  names.sort((a,b)=>Number(focus.includes(b))-Number(focus.includes(a)));
  return names.map((n,j)=>{const records=cd[0].filter(c=>c[5]===n),notes=cd[1].filter(x=>x[0].startsWith(n+' ')),col=n==='工程'?i:CI(n);
   const b=metricBlockData(r,col,[records,notes],SELECTION_WORDS[n]||n);
   if(n==='工程'){const c=records.find(c=>c[4]);b.shown=c?c[0]:'—（記録なし）'}
   b.heading=true;b.collapsed=focus.length?!focus.includes(n):j>0;return b})}
 return [metricBlockData(r,i,cellDetail(r,i)||[[],[]])]}
// 列を持たない項目（事業概要・枠の違い）。詳細 [候補, note, 表示セル] を、列のある項目と同じ metricBlockData でブロックにする（専用の描画はない）。
// 年度の言い方（28卒・前年度）は枠から決めるので、枠を行に見立てて渡す。枠の違いが無い（項目自体が無いデータ）枠にはブロックを出さない。
const refSlot=r=>r[NC].slot||r[NC].slots[0],slotRow=s=>({[NC]:{slot:s}});
function slotDistinctionBlock(s,multi){const f=s.slot_distinction;if(!f)return null;
 const b=metricBlockData(slotRow(s),-1,f,'枠の違い',f[2]);
 b.heading='枠の違い'+(multi?'：'+s.name+(s.year?'（'+slotYear(s,s.year)+'）':''):'');return b}
function overviewBlock(r){const f=((r[NC].p&&D.companies[r[NC].p])||{}).business_overview;
 return f?metricBlockData(slotRow(refSlot(r)),-1,f,'事業概要',f[2]):null}
function cellPop(r,i){return p=>{const blocks=metricBlocks(r,i),selection=D.columns[i]==='選考'||D.fold[i][0]==='ssub';
 popHead(p,selection?'選考':blocks[0].name,contextOf(r),[D.desc[i].short,...D.desc[i].definition]);
 blocks.forEach(b=>renderMetricBlock(p,b))}}
// 右パネルの、列を持たない項目のポップアップ。見出し・定義・ブロックは列のある項目と同じ popHead／renderMetricBlock。
function itemPop(r,key,block){const it=D.items[key];return p=>{popHead(p,it.label,contextOf(r),[it.short,...it.definition]);renderMetricBlock(p,block)}}
// 選考の注記：落ち着いたコールアウト
function renderNotes(p,notes){
 notes.forEach(n=>{const d=el('div',undefined,'callout'),label=el('div',n[0],'k');badges(label,n[2]);
  d.append(label,el('div',D.notes[n[1]],'note'));p.append(d)})}
const COL_MAP=new Map(D.columns.map((c,i)=>[c,i])),CI=n=>{const i=COL_MAP.get(n);return i===undefined?-1:i},unitOf=i=>{const m=/（(.+)）$/.exec(D.full[i]);return m?m[1]:''};
function valNode(c,nb){const v=el('span');if(c[0]==='—'){v.className='na';v.append('—');return v}
 if(c[0]===NE)v.className='na';
 if(c[4])v.append(el('span',c[4],'pre'),' ');v.append(vnode(c));if(c[6]==='more')v.append(el('span','〜','approx'));if(!nb)badges(v,c[2]);return v} // nb: バッジは付けない（呼び出し側が別の場所に置く）
function windowDate(w,k){const on=shiftOn&&w[k+'1']!==undefined&&w[k+'1']!==w[k];return [on?w[k+'1']:w[k],on]}
// --- 右パネル：スティッキーヘッダ → KPI → 事業概要 → 枠の違い → 初任給（学位別）→ 選考工程 → 募集回 → 企業情報 ---
// 根拠があって押せる部品は clickable で同じ操作（クリック・Enter・Space）にそろえる。
function clickable(node,pop){node.classList.add('hasd');node.title='クリックで値の根拠を表示';node.tabIndex=0;
 node.onclick=()=>openPop(node,pop);node.onkeydown=e=>{if(e.target===node&&(e.key==='Enter'||e.key===' ')){e.preventDefault();openPop(node,pop)}};return node}
// 初任給の学位切替（見出し2行目と右パネルKPIの同じ部品）。どちらも view.degree と同期し、操作は見出しの並べ替え・KPIのポップアップに伝えない
function degreeSelect(cls){const s=el('select',undefined,cls);s.setAttribute('aria-label','初任給の学位');s.title='初任給の学位（表と右パネルで共通）';
 [...DEGREE_NAMES,'最大'].forEach(d=>{const o=el('option',d);o.value=d;s.append(o)});s.value=view.degree;
 ['click','mousedown','pointerdown','keydown','dblclick'].forEach(t=>s.addEventListener(t,e=>e.stopPropagation()));
 s.onchange=()=>setDegree(s.value);return s}
function winCard(w,past){const div=el('div',undefined,'win'+(past?' past':'')),dd=el('div',undefined,'d'),n=el('div',undefined,'n');n.append(w.name);
 if(past)n.append(el('span','終了','b done'));div.append(n);
 [['開始','open'],['締切','deadline']].forEach(([l,k])=>{const [t,on]=windowDate(w,k),e=!t||t==='—';
  const dt=el('span',undefined,'dt'+(e?' e':'')),b=el('b',e?'未定':t,on&&!e?'sh':'');if(on&&!e)b.title=SHT;dt.append(l,b);dd.append(dt)});
 div.append(dd);return div}
// 締切済みの除外の切替（日程の見出しと右パネルの「募集回」で同じ部品。view.excludePast で同期）。クリックは見出しの説明ポップアップ・パネルに伝えない
const CHECK='M3 8.5L6.5 12L13 4.5';
function fillExcludeToggle(b,cls){const on=!!view.excludePast;b.className=cls+(on?' on':'');b.setAttribute('aria-pressed',String(on));
 b.title=on?'締切済みの募集回を除外中（クリックで解除）':'締切が今日より前の募集回を対象外にする（受付中・締切が未記載・未定・後日案内の回は残す）';return b}
function excludeToggle(cls){const b=el('button',undefined,cls),i=el('span',undefined,'chk-i');b.type='button';
 i.innerHTML='<svg viewBox="0 0 16 16" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="'+CHECK+'"/></svg>';
 b.append(i,el('span','締切済除外'));
 b.onclick=e=>{e.stopPropagation();setView(()=>{view.excludePast=!view.excludePast})};
 b.addEventListener('keydown',e=>e.stopPropagation());return fillExcludeToggle(b,cls)}
function psec(title,extra,unit){const s=el('section',undefined,'psec'),h=el('div',undefined,'psec-h'),h3=el('h3',title);if(unit){h3.textContent='';h3.append(title,el('span','・'+unit,'unit-s'),'）')}h.append(h3);if(extra)h.append(extra);s.append(h);return s}
function renderPanel(){
 const p=document.getElementById('panel');p.replaceChildren();
 const head=el('div',undefined,'p-head'),title=el('div',undefined,'p-title'),x=el('button','×','p-close');x.type='button';x.title='パネルを閉じる';x.setAttribute('aria-label','パネルを閉じる');
 x.onclick=()=>narrow()?closeSheet():setPanel(false);
 if(!selected){title.append(el('h2','詳細'),x);head.append(title);
  p.append(head,el('div','行をクリックすると、募集回・選考工程・企業情報を表示します','p-empty'));return}
 const d=selected[NC],r=selected,body=el('div',undefined,'p-body');
 title.append(el('h2',d.title[0]),x);head.append(title);
 if(d.title.length>1){const ps=el('div',undefined,'p-slots'),by=new Map(slotsOf(r).map(s=>[s.name,s]));
  d.title.slice(1).forEach(n=>ps.append(el('span',n,'slot-pill'+(by.get(n)&&by.get(n).prev?' prev':''))));head.append(ps)}
 if(d.pub)head.append(el('div','採用元: '+d.pub,'p-pub'));
 p.append(head,body);
 // 1項目の行（企業情報・学位別）。pop があれば（値の根拠があれば）クリックでポップアップ
 const fact=(ul,label,c,pop)=>{const li=el('li'),v=valNode(c);v.classList.add('v');
  li.append(el('span',label,'l'),v);if(pop)clickable(li,pop);ul.append(li)};
 // KPI：最上部の6指標。2列×3段（初任給が主役、右に最初の締切）
 const kpi=el('div',undefined,'kpi');
 [['初任給',1],['最初の締切'],['平均年収'],['月残業'],['年間休日'],['有給取得']].forEach(([n,primary])=>{const i=CI(n);if(i<0)return;
  const c=r[i],card=el('div',undefined,'kpi-card stat'+(primary?' primary':'')),v=el('div',undefined,'v'),u=n==='初任給'?'万円/月':unitOf(i);
  const lab=el('div',undefined,'l');lab.append(el('span',n));if(n==='初任給')lab.append(degreeSelect('panel-degree-select'));card.append(lab);
  v.append(valNode(c));if(u&&c[0]!=='—'&&c[0]!==NE)v.append(el('span',u,'un'));card.append(v);
  if(cellDetail(r,i))clickable(card,cellPop(r,i));kpi.append(card)});
 body.append(kpi);
 // 事業概要：全幅の文章。根拠があれば見出し右の「出典」かブロックのクリックでポップアップ
 const ov=((d.p&&D.companies[d.p])||{}).business_overview,overview=overviewBlock(r),ovPop=overview&&itemPop(r,'business_overview',overview);
 let srcBtn=null;if(ovPop){srcBtn=el('button','出典','src-btn');srcBtn.type='button';srcBtn.onclick=()=>openPop(srcBtn,ovPop)}
 const sOv=psec(D.items.business_overview.label,srcBtn),ovText=el('div',undefined,'p-text');ovText.append(valNode(ov?ov[2]:['—']));
 if(ovPop)clickable(ovText,ovPop);sOv.append(ovText);body.append(sOv);
 // 枠の違い：枠ごとに「枠名（上段）＋説明文（下段）」。説明のある枠を先に、すべて未記載なら1行だけ
 const slotsHere=[...new Map(slotsOf(r).map(s=>[s.name,s])).values()];
 if(slotsHere.length){const sS=psec('枠の違い'),has=s=>s.slot_distinction&&s.slot_distinction[2][0]!=='—',list=el('div',undefined,'slot-list');
  const ordered=[...slotsHere.filter(has),...slotsHere.filter(s=>!has(s))];
  if(!slotsHere.some(has))list.append(el('div','記載なし','p-text na'));
  else ordered.forEach(s=>{const f=s.slot_distinction,item=el('div',undefined,'slot-item'),hd=el('div',undefined,'sn-row'),bg=el('span',undefined,'badges');
   if(f)badges(bg,f[2][2]);hd.append(el('span',(s.cell||r[1])[0],'sn'),bg);item.append(hd); // 枠名は左、印のバッジは右（本文と分ける）
   const t=el('div',undefined,'sd2');t.append(valNode(f?f[2]:['—'],true));item.append(t);
   if(f)clickable(item,itemPop(r,'slot_distinction',slotDistinctionBlock(s,false)));list.append(item)});
  sS.append(list);body.append(sS)}
 // 初任給（学位別）：3列のミニカード
 const sD=psec('初任給（学位別','','万円/月'),grid=el('div',undefined,'deg-grid');
 DEGREE_NAMES.forEach(n=>{const i=CI(n+'初任給');if(i<0)return;const c=r[i],card=el('div',undefined,'deg-card'),v=el('div',undefined,'v'),hd=el('div',undefined,'dh'),bg=el('span',undefined,'badges');
  badges(bg,c[0]==='—'?'':c[2]);hd.append(el('span',n,'l'),bg);v.append(valNode(c,true));card.append(hd,v); // 上段=学位名＋バッジ、下段=数値
  if(cellDetail(r,i))clickable(card,cellPop(r,i));grid.append(card)});
 sD.append(grid);body.append(sD);
 // 選考工程：番号付きのタイムライン
 const sP=psec('選考工程');badges(sP.firstChild,d.process&&d.process.marks);body.append(sP);
 if(!d.process)sP.append(el('div',d.mixed?'≠　枠ごとに異なります':'—','na'));
 else{const ol=el('ol',undefined,'steps');d.process.stages.forEach(st=>{const li=el('li'),sp=el('span');
  st.forEach((x,i)=>{if(i)sp.append(' ／ ');sp.append(x)});li.append(sp);ol.append(li)});sP.append(ol)}
 renderNotes(sP,d.process_notes||[]);
 // 募集回：募集回名と開始・締切の日程ピル。締切済みの除外中は、有効な回を上に、終わった回は「終了した募集回（N件）」に折りたたむ
 const sW=psec('募集回');badges(sW.firstChild,d.wmarks);sW.firstChild.append(excludeToggle('panel-exclude-past'));body.append(sW);
 if(!d.windows.length)sW.append(el('div','—','na'));
 const done=view.excludePast?d.windows.filter(w=>isPastWindow(w,todayStr)):[],live=view.excludePast?d.windows.filter(w=>!isPastWindow(w,todayStr)):d.windows;
 live.forEach(w=>sW.append(winCard(w,false)));
 if(view.excludePast&&d.windows.length&&!live.length)sW.append(el('div','受付中・今後の募集回はありません','na empty-win'));
 if(done.length){const det=el('details',undefined,'past-windows');det.append(el('summary','終了した募集回（'+done.length+'件）'));done.forEach(w=>det.append(winCard(w,true)));sW.append(det)}
 // 企業情報（配属先）：ラベル124px・値は右揃えの2列表
 const skip=new Set([...D.columns.filter((_,i)=>D.fold[i][0]==='ssub'||D.fold[i][0]==='isub'),'配属先','採用元','応募枠','最初の募集開始','最初の締切','選考','初任給','平均年収','月残業','年間休日','有給取得']);
 const sF=psec('企業情報（配属先）'),ul=el('ul',undefined,'facts');
 D.columns.filter(n=>!skip.has(n)&&!/^(学士|修士|博士)/.test(n)).forEach(n=>{const i=CI(n);
  fact(ul,n+(unitOf(i)?'（'+unitOf(i)+'）':''),r[i],cellDetail(r,i)&&cellPop(r,i))});
 sF.append(ul);body.append(sF);
}
// --- 行のホバー：:hover で行の背景を変えると、ポインターの下を行が通るたびに表を描き直す。半透明の1枚の帯（#hv）を、専用の層で transform だけ動かして表す。選択中の行は従来どおり選択色のまま ---
const hv=document.getElementById('hv');let hoverTr=null,hoverFrame=0;
// 帯の位置は座標の計測（強制レイアウト）が要る。ポインターの動きには即座に追従し、行の入れ替わり・選択の変更のあとは、描画のあとの次のフレームで1回だけ付け直す（ホバー中でなければ何も計測しない）
function placeHover(){
 const tr=hoverTr;
 if(!tr||!tr.isConnected||tr===selTr){hv.hidden=true;return}
 const r=tr.getBoundingClientRect(),w=hv.parentNode,wr=w.getBoundingClientRect();
 hv.style.transform='translateY('+(r.top-wr.top-w.clientTop+w.scrollTop)+'px)';
 hv.style.height=r.height+'px';hv.style.width=tb.parentNode.getBoundingClientRect().width+'px';hv.hidden=false}
function showHover(tr){hoverTr=tr;placeHover()}
function refreshHover(){
 if(!hoverTr||!hoverTr.isConnected||hoverTr===selTr){hv.hidden=true;return}
 if(!hoverFrame)hoverFrame=requestAnimationFrame(()=>{hoverFrame=0;placeHover()})}
// 右パネルの先頭へ戻すのも、同期で scrollTop に触れるとレイアウトを強制する。次のフレームで行う
let panelFrame=0;
function panelTop(){if(!panelFrame)panelFrame=requestAnimationFrame(()=>{panelFrame=0;document.getElementById('panel').scrollTop=0})}
// 結合した配属先セルは先頭の行のセルなので、その上では持ち主の行ではなく、ポインターの高さにある行に帯を出す（結合した行の中を二分探索）
function rowAt(e){
 const td=e.target.closest('td'),tr=td&&td.parentNode;
 if(!tr||td.rowSpan<2)return tr||null;
 const rows=tb.rows,i0=tr.sectionRowIndex;let lo=0,hi=td.rowSpan-1;
 while(lo<hi){const m=(lo+hi+1)>>1;if(rows[i0+m].getBoundingClientRect().top<=e.clientY)lo=m;else hi=m-1}
 return rows[i0+lo]}
tb.addEventListener('pointerover',e=>showHover(rowAt(e)));
tb.addEventListener('pointermove',e=>{const td=e.target.closest('td');if(td&&td.rowSpan>1)showHover(rowAt(e))}); // 結合したセルの中では要素が変わらないので、動くたびに行を見直す
tb.addEventListener('pointerleave',()=>showHover(null));
// --- ポップアップの閉じ方：マウスの離脱（leaveClose）・外側のクリック・Esc・×。位置は表・ページの動きに追従 ---
document.addEventListener('pointerdown',e=>{if(!pop.hidden&&!pop.contains(e.target))closePop()});
document.addEventListener('keydown',e=>{
 if(e.key==='Escape'){if(!pop.hidden)closePop();else closeSheet();return}
 if(e.key==='/'&&!e.ctrlKey&&!e.metaKey&&!e.altKey&&!/^(INPUT|TEXTAREA|SELECT)$/.test((e.target||{}).tagName||'')&&!hm.open){e.preventDefault();q.focus();q.select()}});
addEventListener('resize',placePop);
document.addEventListener('scroll',e=>{if(!pop.contains(e.target))placePop()},true);
pop.addEventListener('toggle',()=>{measureNotes();placePop()},true);
new ResizeObserver(()=>{measureNotes();placePop()}).observe(pop);
// --- ツールバー：画面全体に影響する操作だけ（検索・業種・データ条件）。列・学位・開閉は影響範囲の最小のスコープ（見出し・右パネル）に置く ---
const q=document.getElementById('q'),qc=document.getElementById('q-clear'),ind=document.getElementById('industry-filter'),rst=document.getElementById('reset-btn');
function syncTools(){qc.hidden=!q.value;rst.hidden=!(query||industry)}
q.oninput=e=>{query=e.target.value.trim().toLowerCase();syncTools();render()};
qc.onclick=()=>{q.value='';query='';syncTools();render();q.focus()};
// 業種の選択肢は「業種」列（主な事業）の値から作る。並びは日本標準産業分類の順（セルのソートキー）
{const seen=new Map();original.rows.forEach(r=>{const c=r[CI('業種')];if(c&&c[0]!=='—'&&!seen.has(c[0]))seen.set(c[0],String(c[1]??''))});
 [...seen].sort((a,b)=>a[1].localeCompare(b[1])||a[0].localeCompare(b[0],'ja')).forEach(([t])=>{const o=el('option',t);o.value=t;ind.append(o)})}
ind.onchange=()=>{industry=ind.value;syncTools();render()};
rst.onclick=()=>{q.value='';query='';industry='';ind.value='';syncTools();render()};
prx.onchange=()=>setView(()=>{view.previous=prx.checked});
unx.onchange=()=>setView(()=>{view.unofficial=unx.checked});
shx.onchange=()=>setView(()=>{view.shift=shx.checked});
// スマホは検索欄だけ常時表示し、そのほかの絞り込み・表示は「絞込・表示」で開く
const toolbar=document.getElementById('toolbar'),ft=document.getElementById('filter-toggle');
ft.onclick=()=>{const open=!toolbar.classList.contains('open');toolbar.classList.toggle('open',open);ft.setAttribute('aria-expanded',String(open));ft.textContent=open?'絞込・表示 ▴':'絞込・表示 ▾'};
// --- Top Bar：使い方ダイアログ・テーマ・詳細パネルの開閉 ---
const hm=document.getElementById('help-modal'),app=document.getElementById('app'),layout=document.getElementById('layout'),pt=document.getElementById('panel-toggle');
document.getElementById('help-btn').onclick=()=>{closePop();if(hm.showModal)hm.showModal();else hm.setAttribute('open','')};
const closeHelp=()=>{if(hm.close)hm.close();else hm.removeAttribute('open')};
document.getElementById('help-close').onclick=closeHelp;
hm.addEventListener('click',e=>{if(e.target===hm)closeHelp()});
const TK='viewerTheme',PK='viewerPanelOpen';
document.getElementById('theme-btn').onclick=()=>{const cur=document.documentElement.dataset.theme||(matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light'),next=cur==='dark'?'light':'dark';
 document.documentElement.dataset.theme=next;try{localStorage.setItem(TK,next)}catch(e){}};
let panelOpen=true;try{panelOpen=localStorage.getItem(PK)!=='0'}catch(e){}
function setPanel(on){panelOpen=on;try{localStorage.setItem(PK,on?'1':'0')}catch(e){}applyPanel()}
function applyPanel(){layout.classList.toggle('no-panel',!panelOpen);pt.setAttribute('aria-pressed',String(panelOpen));refreshHover()}
pt.onclick=()=>setPanel(!panelOpen);
// スマホ：行のタップで #panel を下からせり上げる。背景のタップか × で一覧へ戻る
function openSheet(){app.classList.add('sheet-open')}
function closeSheet(){app.classList.remove('sheet-open')}
document.getElementById('sheet-backdrop').onclick=closeSheet;
document.getElementById('built-at').textContent='生成: '+D.built_at+(D.skipped?'（旧形式等で '+D.skipped+' 件を除外）':'');
applyPanel();computeVis();buildHeader();displayRows();render();
}
