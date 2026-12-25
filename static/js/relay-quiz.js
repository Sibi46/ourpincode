(() => {
 document.querySelectorAll('[data-copy-relay]').forEach(button=>button.addEventListener('click',async()=>{
  const scope=button.closest('[data-relay-share-controls]');
  const field=scope.querySelector('[data-relay-link]'),status=scope.querySelector('[data-copy-status]');
  try {if(navigator.clipboard&&window.isSecureContext){await navigator.clipboard.writeText(field.value);}else{field.focus();field.select();if(!document.execCommand('copy'))throw Error('copy');}status.textContent='Challenge link copied. Share it with your friend!';}
  catch(_){field.focus();field.select();status.textContent='Select and copy the challenge link above.';}
 }));
 const popup=document.querySelector('[data-relay-result]');
 if(popup){
  let opener=null;
  function open(trigger){opener=trigger||null;if(!popup.open)popup.showModal();}
  document.querySelectorAll('[data-relay-share-open]').forEach(button=>button.addEventListener('click',()=>open(button)));
  popup.querySelectorAll('[data-relay-result-close]').forEach(button=>button.addEventListener('click',()=>popup.close()));
  popup.addEventListener('click',event=>{if(event.target===popup){const b=popup.getBoundingClientRect();if(event.clientX<b.left||event.clientX>b.right||event.clientY<b.top||event.clientY>b.bottom)popup.close();}});
  popup.addEventListener('close',()=>{const target=opener||document.querySelector('.relay-question input[name=answer], [data-relay-share-open], form[action$="/next/"] button');if(target)target.focus({preventScroll:true});});
  if(popup.dataset.autoOpen==='true')open();
 }
 const input=document.querySelector('.relay-editor input[type=file][name=image]');
 const preview=document.querySelector('[data-relay-image-preview]'),status=document.querySelector('[data-relay-image-status]');
 if(input&&preview){
  let url=null;const initial=preview.getAttribute('src');
  input.addEventListener('change',async()=>{
   if(url)URL.revokeObjectURL(url);url=null;status.textContent='';
   const file=input.files[0];
   if(!file){if(initial){preview.src=initial;preview.hidden=false;}else preview.hidden=true;return;}
   if(file.size>5*1024*1024){status.textContent='Choose an image no larger than 5 MB.';preview.hidden=true;return;}
   url=URL.createObjectURL(file);preview.src=url;
   try{await preview.decode();preview.hidden=false;}catch(_){preview.hidden=true;status.textContent='Choose a valid JPEG, PNG or WebP image.';}
  });
  addEventListener('pagehide',()=>{if(url)URL.revokeObjectURL(url);});
 }
})();
