
const {JSDOM}=require('/tmp/node_modules/jsdom');
const ui=require('/home/user/messenger/tests/ui_scripts');
const dom=new JSDOM(ui.htmlShell(),{url:'http://localhost:8000/',runScripts:'dangerously',pretendToBeVisual:true});
const w=dom.window, d=w.document;
w.fetch=()=>Promise.resolve({ok:true,status:200,json:async()=>({})});
w.WebSocket=class{constructor(){this.readyState=1}send(){}close(){this.readyState=3}};
ui.run(w);
setTimeout(()=>{
  const hint=d.querySelector('#auth-hint');
  console.log('login: hidden=',hint.classList.contains('hidden'),'ac=',d.querySelector('#auth-password').getAttribute('autocomplete'));
  d.querySelector('.tab[data-tab="register"]').dispatchEvent(new w.MouseEvent('click',{bubbles:true}));
  console.log('register: visible=',!hint.classList.contains('hidden'),'ac=',d.querySelector('#auth-password').getAttribute('autocomplete'));
  console.log('text=',hint.textContent.replace(/\s+/g,' ').trim());
  d.querySelector('.tab[data-tab="login"]').dispatchEvent(new w.MouseEvent('click',{bubbles:true}));
  console.log('back login: hidden=',hint.classList.contains('hidden'));
},300);
