'use strict';
const crypto=require('node:crypto');
const KIND='verseview-encrypted-settings',VERSION=1;
function validPassword(value){return typeof value==='string'&&value.length>=12&&value.length<=1024&&!/[\x00-\x1f\x7f]/.test(value);}
function derive(password,salt){return new Promise((resolve,reject)=>crypto.scrypt(password,salt,32,{N:1<<15,r:8,p:1,maxmem:64*1024*1024},(error,key)=>error?reject(error):resolve(key)));}
async function encryptPortable(bytes,password){
 if(!Buffer.isBuffer(bytes)||bytes.length>8*1024*1024||!validPassword(password))throw new Error('Use a password of 12–1024 characters and a settings file under 8 MB.');
 const salt=crypto.randomBytes(16),iv=crypto.randomBytes(12),key=await derive(password,salt),cipher=crypto.createCipheriv('aes-256-gcm',key,iv);
 cipher.setAAD(Buffer.from(`${KIND}:${VERSION}`));const encrypted=Buffer.concat([cipher.update(bytes),cipher.final()]);
 return Buffer.from(JSON.stringify({kind:KIND,version:VERSION,kdf:'scrypt-32768',cipher:'aes-256-gcm',salt:salt.toString('base64'),iv:iv.toString('base64'),tag:cipher.getAuthTag().toString('base64'),data:encrypted.toString('base64')}));
}
async function decryptPortable(bytes,password){
 if(!Buffer.isBuffer(bytes)||bytes.length>12*1024*1024||!validPassword(password))throw new Error('Choose a valid encrypted settings file and enter its password.');
 let envelope;try{envelope=JSON.parse(bytes.toString('utf8'));}catch{throw new Error('Choose a valid encrypted settings file.');}
 if(envelope?.kind!==KIND||envelope.version!==VERSION||envelope.kdf!=='scrypt-32768'||envelope.cipher!=='aes-256-gcm')throw new Error('Unsupported encrypted settings format.');
 const decode=(value,size)=>{if(typeof value!=='string'||value.length>12*1024*1024)throw new Error();const out=Buffer.from(value,'base64');if(out.length!==size&&size!==null)throw new Error();return out;};
 try{const salt=decode(envelope.salt,16),iv=decode(envelope.iv,12),tag=decode(envelope.tag,16),data=decode(envelope.data,null),key=await derive(password,salt),decipher=crypto.createDecipheriv('aes-256-gcm',key,iv);decipher.setAAD(Buffer.from(`${KIND}:${VERSION}`));decipher.setAuthTag(tag);return Buffer.concat([decipher.update(data),decipher.final()]);}
 catch{throw new Error('Password is incorrect or the encrypted settings file is damaged. Nothing was imported.');}
}
function isPortableEnvelope(bytes){try{return JSON.parse(bytes.toString('utf8'))?.kind===KIND;}catch{return false;}}
module.exports={encryptPortable,decryptPortable,isPortableEnvelope,validPassword};
