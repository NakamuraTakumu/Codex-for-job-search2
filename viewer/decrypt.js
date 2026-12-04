// --- 復号：PBKDF2-HMAC-SHA256 → AES-256-GCM → gzip 展開。導出した鍵のバイト列だけを sessionStorage に保持する ---
const E=JSON.parse(document.getElementById('data').textContent);
const SK='viewerKey',b2u=v=>Uint8Array.from(atob(v),c=>c.charCodeAt(0));
const u2b=u=>btoa(String.fromCharCode(...u));
async function decryptWith(keyBytes){
 const k=await crypto.subtle.importKey('raw',keyBytes,'AES-GCM',false,['decrypt']);
 const pt=await crypto.subtle.decrypt({name:'AES-GCM',iv:b2u(E.iv)},k,b2u(E.ct));
 return JSON.parse(await new Response(new Blob([pt]).stream().pipeThrough(new DecompressionStream('gzip'))).text())}
async function deriveBytes(pw){
 const m=await crypto.subtle.importKey('raw',new TextEncoder().encode(pw),'PBKDF2',false,['deriveBits']);
 return new Uint8Array(await crypto.subtle.deriveBits({name:'PBKDF2',salt:b2u(E.salt),iterations:Number(E.iterations),hash:E.hash},m,256))}
function show(D){document.getElementById('lock').hidden=true;document.getElementById('app').hidden=false;start(D)}
(async()=>{
 const lock=document.getElementById('lock'),form=document.getElementById('lockform'),pw=document.getElementById('pw'),err=document.getElementById('lockerr'),btn=document.getElementById('lockbtn');
 if(!(window.crypto&&crypto.subtle)){err.textContent='復号には HTTPS またはローカルHTTPサーバー（localhost）が必要です。';btn.disabled=true;return}
 if(!window.DecompressionStream){err.textContent='復号には gzip 展開に対応したブラウザー（DecompressionStream）が必要です。';btn.disabled=true;return}
 try{const s=sessionStorage.getItem(SK);if(s){try{show(await decryptWith(b2u(s)));return}catch(e){sessionStorage.removeItem(SK)}}}catch(e){}
 form.addEventListener('submit',async ev=>{
  ev.preventDefault();err.textContent='';btn.disabled=true;
  let D,bytes;
  try{bytes=await deriveBytes(pw.value.trim());D=await decryptWith(bytes)}
  catch(e){err.textContent='合言葉が違います。';btn.disabled=false;pw.select();pw.focus();return}
  try{sessionStorage.setItem(SK,u2b(bytes))}catch(e){}
  pw.value='';show(D)});
 pw.focus()})();
