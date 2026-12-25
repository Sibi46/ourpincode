(() => {
 const button=document.querySelector('[data-copy-relay]');
 if(!button)return;
 button.addEventListener('click', async()=>{
  const field=document.querySelector('[data-relay-link]'),status=document.querySelector('[data-copy-status]');
  try {if(navigator.clipboard&&window.isSecureContext){await navigator.clipboard.writeText(field.value);}else{field.focus();field.select();if(!document.execCommand('copy'))throw Error('copy');}status.textContent='Challenge link copied. Share it with your friend!';}
  catch(_){field.focus();field.select();status.textContent='Select and copy the challenge link above.';}
 });
})();
