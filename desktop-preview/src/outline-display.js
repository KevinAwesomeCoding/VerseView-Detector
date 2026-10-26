'use strict';
if(window.outlineDisplay)window.outlineDisplay.onText(text=>{document.getElementById('outline-text').textContent=text;});
else document.addEventListener('keydown',event=>{if(event.key==='Escape')window.close();});
