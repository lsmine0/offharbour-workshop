"""GLSL 1.20 WoT-channel preview, approximate BRDF/lighting, not game shader parity."""
VERTEX='''#version 120
varying vec3 eyePosition;
varying vec3 eyeNormal;
varying vec2 texUV;
varying vec4 tint;
uniform vec2 uvOffset;
void main(){
 vec4 p=gl_ModelViewMatrix*gl_Vertex;
 eyePosition=p.xyz; eyeNormal=normalize(gl_NormalMatrix*gl_Normal);
 texUV=gl_MultiTexCoord0.xy+uvOffset; tint=gl_Color;
 gl_Position=gl_ProjectionMatrix*p;
}
'''
FRAGMENT='''#version 120
varying vec3 eyePosition;
varying vec3 eyeNormal;
varying vec2 texUV;
varying vec4 tint;
uniform sampler2D amMap;
uniform sampler2D normalMap;
uniform sampler2D gmmMap;
uniform sampler2D aoMap;
uniform int hasAM;
uniform int hasNormal;
uniform int hasGMM;
uniform int hasAO;
uniform int normalGA;
uniform int normalANM;
uniform int aoGreen;
uniform int flipNormalY;
uniform int alphaTest;
uniform int alphaClipSource;
uniform float alphaCutoff;
uniform float roughnessValue;
uniform float metallicValue;
uniform float ambientValue;
uniform int diagnostic;
void main(){
 vec4 am=hasAM==1?texture2D(amMap,texUV):tint;
 float clipValue=am.a;
 if(hasNormal==1 && alphaClipSource==1)clipValue=texture2D(normalMap,texUV).r;
 if(hasNormal==1 && alphaClipSource==2)clipValue=texture2D(normalMap,texUV).b;
 if(alphaTest==1 && clipValue<alphaCutoff) discard;
 vec3 N=normalize(eyeNormal);
 if(!gl_FrontFacing) N=-N;
 if(hasNormal==1){
  vec4 raw=texture2D(normalMap,texUV);
  vec2 xy=(normalANM==1?vec2(raw.a,raw.g):(normalGA==1?raw.ga:raw.rg))*2.0-1.0;
  if(flipNormalY==1) xy.y=-xy.y;
  vec3 tn=normalize(vec3(xy,sqrt(max(0.0001,1.0-dot(xy,xy)))));
  vec3 q1=dFdx(eyePosition);vec3 q2=dFdy(eyePosition);
  vec2 st1=dFdx(texUV);vec2 st2=dFdy(texUV);
  float det=st1.x*st2.y-st1.y*st2.x;
  if(abs(det)>0.00000001){
   vec3 T=(q1*st2.y-q2*st1.y)/det;
   vec3 B=(q2*st1.x-q1*st2.x)/det;
   T=normalize(T-N*dot(N,T));
   B=normalize(B-N*dot(N,B)-T*dot(T,B));
   N=normalize(T*tn.x+B*tn.y+N*tn.z);
  }
 }
 vec4 gmm=hasGMM==1?texture2D(gmmMap,texUV):vec4(1.0-roughnessValue,metallicValue,0.0,1.0);
 float roughness=clamp(1.0-gmm.r,0.08,1.0);float metallic=clamp(gmm.g,0.0,1.0);
 vec4 aoRaw=hasAO==1?texture2D(aoMap,texUV):vec4(1.0);
 float ao=aoGreen==1?aoRaw.g:aoRaw.r;
 if(diagnostic==1){gl_FragColor=vec4(N*.5+.5,1);return;}
 if(diagnostic==2){gl_FragColor=vec4(vec3(roughness),1);return;}
 if(diagnostic==3){gl_FragColor=vec4(vec3(ao),1);return;}
 vec3 albedo=pow(max(am.rgb,vec3(0.0)),vec3(2.2));
 vec3 L=normalize(vec3(.45,.7,.5));vec3 V=normalize(-eyePosition);vec3 H=normalize(L+V);
 float ndl=max(dot(N,L),0.0);float ndh=max(dot(N,H),0.0);
 vec3 f0=mix(vec3(.04),albedo,metallic);
 float power=mix(180.0,3.0,roughness*roughness);
 vec3 diffuse=albedo*(1.0-metallic)*ndl;
 vec3 specular=f0*pow(ndh,power)*(power+2.0)/16.0*ndl;
 vec3 color=albedo*ambientValue*ao+diffuse*.8+specular;
 color=color/(color+vec3(1.0));
 gl_FragColor=vec4(pow(max(color,vec3(0.0)),vec3(1.0/2.2)),1.0);
}
'''
