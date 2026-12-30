(()=>{
 const el=id=>document.getElementById(id);let csrf='',resetToken=location.hash.slice(1);
 if(resetToken)history.replaceState(null,'',location.pathname);
 const show=panel=>{for(const id of ['login','setup','forgot','reset'])el(id+'-panel').hidden=id!==panel;};
 async function request(action,body){
  const response=await fetch('/api/auth/'+action,{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':csrf},body:JSON.stringify(body)});
  const result=await response.json();if(!response.ok)throw Error(result.error||'Request failed.');return result;
 }
 for(const action of ['login','setup','forgot','reset'])el(action+'-form').addEventListener('submit',async event=>{
  event.preventDefault();const button=event.target.querySelector('button');if(button.disabled)return;button.disabled=true;el('auth-message').textContent='Working…';
  try{
   const data=action==='login'?{email:el('login-email').value,password:el('login-password').value,remember:el('remember').checked}:action==='setup'?{setup_key:el('setup-key').value,email:el('setup-email').value,password:el('setup-password').value,confirmation:el('setup-confirmation').value}:action==='forgot'?{email:el('forgot-email').value}:{token:resetToken,password:el('reset-password').value,confirmation:el('reset-confirmation').value};
   const result=await request(action,data);if(result.csrf)csrf=result.csrf;
   if(action==='login'||action==='setup'){location.assign('/');return;}
   el('auth-message').textContent=result.message;
   if(action==='reset'){resetToken='';show('login');el('reset-form').reset();}
  }catch(error){el('auth-message').textContent=error.message;}
  finally{button.disabled=false;}
 });
 el('show-forgot').onclick=()=>{show('forgot');el('forgot-email').value=el('login-email').value;};
 (async()=>{try{
  const response=await fetch('/api/auth/state');const state=await response.json();if(!response.ok)throw Error(state.error||'Could not load sign-in.');csrf=state.csrf;document.body.dataset.authReady='true';
  if(resetToken){show('reset');return;}
  if(state.user){location.replace('/');return;}
  show(state.configured?'login':'setup');
  if(!state.configured&&!state.setup_enabled){el('setup-form').hidden=true;el('setup-help').textContent='Add an ADMIN_SETUP_KEY of at least 24 characters to the container, then reopen this page. Keep the existing Appdata mapping. This key is used only for the initial setup.';}
 }catch(error){el('auth-message').textContent=error.message;}})();
})();
