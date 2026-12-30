(()=>{
 const el=id=>document.getElementById(id);let editing=null;
 const labels={name:'Owner / contact name',business:'Business name',address:'Business address',phone:'Phone',email:'Business email on invoice',website:'Website',account_name:'Bank account name',account_number:'Account number',sort_code:'Sort code',terms:'Payment terms',logo:'Company logo (optional file path or image URL)'};
 for(const [key,title] of Object.entries(labels)){const label=node('label',title),input=node(key==='address'||key==='terms'?'textarea':'input');input.name=key;input.maxLength=2000;label.append(input);el('user-profile').append(label);}
 function reset(){editing=null;el('user-form').reset();el('user-login-email').readOnly=false;el('user-save').textContent='Create user and email invitation';el('user-cancel').hidden=true;}
 el('user-cancel').onclick=reset;
 async function action(body){await api('/api/users',body);await refresh();await load();}
 async function refresh(){
  if(state?.user?.role!=='admin')return;
  const data=await(await api('/api/users')).json();const menu=el('own-business-contact');menu.replaceChildren(new Option('Choose your own business contact',''));
  for(const contact of state.contacts.filter(c=>c.kind==='customer'))menu.append(new Option(contact.name,String(contact.id)));
  menu.value=data.business_contact_id==null?'':String(data.business_contact_id);
  const list=el('user-list');list.replaceChildren();
  for(const user of data.users){
   const card=node('div',null,'record');card.append(node('strong',user.email),node('p',user.role==='admin'?'Administrator':`${user.profile.business} · Prefix ${user.prefix} · ${user.active?'Enabled':'Disabled'}`));
   if(user.role!=='admin'){
    card.append(node('p','Next invoice to your business: '+user.prefix+String(user.dad_next).padStart(4,'0'),'hint'));
    const edit=node('button','Edit profile','secondary');edit.type='button';edit.onclick=()=>{
     editing=user;el('user-login-email').value=user.email;el('user-login-email').readOnly=true;el('user-prefix').value=user.prefix;
     for(const [key,value] of Object.entries(user.profile)){const input=el('user-profile').querySelector(`[name="${key}"]`);if(input)input.value=value;}
     el('user-save').textContent='Save user profile';el('user-cancel').hidden=false;el('user-prefix').focus();
    };card.append(edit);
    const toggle=node('button',user.active?'Disable access':'Enable access','secondary');toggle.type='button';toggle.onclick=()=>work(async()=>{await action({action:user.active?'disable':'enable',id:user.id});msg('Account access updated.');});card.append(toggle);
   }
   const invite=node('button',user.password_set?'Email password reset':'Resend invitation','secondary');invite.type='button';invite.disabled=!user.active;invite.onclick=()=>work(async()=>{await action({action:'invite',id:user.id});msg('Password email queued.');});card.append(invite);
   const mail=data.mail.find(m=>m.user_id===user.id);if(mail)card.append(node('p','Latest account email: '+mail.state,'hint'));
   list.append(card);
  }
  const audit=el('account-activity');audit.replaceChildren();for(const event of data.audit.slice(0,50))audit.append(node('p',new Date(event.stamp*1000).toLocaleString('en-GB',{timeZone:'Europe/London'})+' · '+event.event.replaceAll('_',' '),'hint'));
 }
 el('users-refresh').onclick=()=>work(refresh);
 el('business-contact-form').onsubmit=event=>{event.preventDefault();work(async()=>{await action({action:'business_contact',contact_id:el('own-business-contact').value===''?null:Number(el('own-business-contact').value)});msg('Own-business contact saved.');});};
 el('user-form').onsubmit=event=>{event.preventDefault();work(async()=>{
  const profile={};for(const input of el('user-profile').querySelectorAll('[name]'))profile[input.name]=input.value;
  await action({action:editing?'update':'create',...(editing?{id:editing.id,version:editing.version}:{}),email:el('user-login-email').value,prefix:el('user-prefix').value,profile});reset();msg('Account saved. Invitations and password emails use the connected sending account.');
 });};
 window.UserAccounts={refresh};
})();
