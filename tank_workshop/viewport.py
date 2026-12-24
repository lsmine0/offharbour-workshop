"""Compatibility OpenGL viewport. Shader parity with WoT remains a measured target."""
import math
from pathlib import Path
import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QSurfaceFormat
from PySide6.QtWidgets import QToolButton
from PySide6.QtOpenGLWidgets import QOpenGLWidget
import shiboken6
from OpenGL.GL import *
from OpenGL.GLU import gluPerspective, gluLookAt, gluProject
from PIL import Image
from . import _none_guard  # noqa: F401  (installs the shiboken None-refcount guard)
from .i18n import tr


def texture_origin(item):
    """Explicit material convention wins; legacy native nodes carry source_model."""
    return item.get('material_settings',{}).get('texture_origin') or (
        'd3d_top_left' if item.get('source_model') else 'obj_bottom_left')


def configure_gl():
    fmt=QSurfaceFormat(); fmt.setVersion(2,1)
    fmt.setProfile(QSurfaceFormat.OpenGLContextProfile.CompatibilityProfile)
    fmt.setDepthBufferSize(24); fmt.setSamples(4)
    QSurfaceFormat.setDefaultFormat(fmt)


class Viewport(QOpenGLWidget):
    picked=Signal(str)
    extended_picked=Signal(str)
    selection_cleared=Signal()
    add_requested=Signal()
    context_requested=Signal(object)
    mirror_requested=Signal()
    drag_started=Signal(str)
    translated=Signal(str,object)
    drag_finished=Signal(str)
    transform_requested=Signal(str)
    transform_updated=Signal(object)
    transform_finished=Signal(bool)
    def __init__(self,parent=None):
        super().__init__(parent)
        self.items=[]; self._source_items=[]; self.preview_transforms={}; self.selected=set();self.active=None;self._outline_cache={}; self.textures={}; self.errors=[]
        self.center=np.zeros(3); self.distance=12.; self.yaw=35.; self.pitch=20.
        self.mode='hangar'; self.wire=False; self.ortho=False; self.last=None
        self.drag_axis=None;self.gizmo_local=False;self.gizmo_enabled=True
        # Opt-in: only hosts whose transform handler understands 'S' turn this on.
        # The main editor's handler treats any non-G payload as a rotation.
        self.allow_scale=False
        # Hosts must apply arbitrary world-axis rotation vectors correctly.
        self.allow_local_rotation=False
        # Opt-in host selection gate. None preserves the main editor's behavior.
        self.selection_locked=False;self.selectable_ids=None
        self.modal_transform=None;self.setMouseTracking(True)
        self.setMinimumSize(560,400); self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        from .camera_navigation import AxisNavigator
        self.axis_navigator = AxisNavigator(self)
        self.navigation_buttons={}
        for name,label,tip in [('right','+X','Right · 3'),('left','−X','Left · Ctrl+3'),('top','+Y','Top · 7'),('bottom','−Y','Bottom · Ctrl+7'),('front','+Z','Front · 1'),('back','−Z','Back · Ctrl+1'),('projection','Persp','Perspective / orthographic · 5')]:
            button=QToolButton(self);button.setText(label);button.setToolTip(tip)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.clicked.connect(self.toggle_projection if name=='projection' else lambda checked=False,view=name:self.set_axis_view(view))
            self.navigation_buttons[name]=button
        self._layout_navigation()
        self.setToolTip(tr('LEFT_CLICK_SELECT_MIDDLE_DRAG_ROTATE_SHIFT_DRAG_PAN_WHEEL_ZO_2'))
    def initializeGL(self):
        glEnable(GL_DEPTH_TEST); glEnable(GL_NORMALIZE); glEnable(GL_MULTISAMPLE)
        glEnable(GL_COLOR_MATERIAL); glColorMaterial(GL_FRONT_AND_BACK,GL_AMBIENT_AND_DIFFUSE)
        glEnable(GL_LIGHT0); glLightfv(GL_LIGHT0,GL_DIFFUSE,(.85,.85,.82,1))
        self.shader=0;self.uniforms={};self.shader_error='';self.diagnostic=0
        try:
            from OpenGL.GL.shaders import compileProgram,compileShader
            from .shaders import VERTEX,FRAGMENT
            self.shader=compileProgram(compileShader(VERTEX,GL_VERTEX_SHADER),compileShader(FRAGMENT,GL_FRAGMENT_SHADER))
        except Exception as e:
            self.shader_error=str(e);self.errors.append('Material shader: '+str(e))
    def material_shader(self,it):
        if not self.shader or self.wire or it.get('collision'):return False
        glUseProgram(self.shader)
        def uniform(name,value,is_float=False):
            location=self.uniforms.setdefault(name,glGetUniformLocation(self.shader,name))
            if is_float:glUniform1f(location,float(value))
            else:glUniform1i(location,int(value))
        maps=it.get('material_maps',{})
        offset=np.asarray(it.get('uv_offset',(0.,0.)),dtype=float)
        if offset.shape!=(2,) or not np.isfinite(offset).all():offset=np.zeros(2)
        offset_location=self.uniforms.setdefault('uvOffset',glGetUniformLocation(self.shader,'uvOffset'))
        glUniform2f(offset_location,float(offset[0]),float(offset[1]))
        for unit,(slot,sampler,flag) in enumerate([('am','amMap','hasAM'),('normal','normalMap','hasNormal'),('gmm','gmmMap','hasGMM'),('ao','aoMap','hasAO')]):
            glActiveTexture(GL_TEXTURE0+unit)
            path=maps.get(slot) or (it.get('texture') if slot=='am' else None)
            texture=self._texture(path,texture_origin(it));glBindTexture(GL_TEXTURE_2D,texture)
            uniform(sampler,unit);uniform(flag,bool(texture))
        cfg=it.get('material_settings',{})
        uniform('normalGA',cfg.get('normal_encoding','rgb')=='ga');uniform('normalANM',cfg.get('normal_encoding','rgb')=='anm');uniform('aoGreen',cfg.get('ao_channel','R')=='G')
        uniform('flipNormalY',cfg.get('flip_normal_y',False));uniform('alphaTest',cfg.get('alpha_test',False))
        uniform('alphaClipSource',1 if cfg.get('normal_encoding')=='anm' else 2 if cfg.get('source_normal_pack_dxt1') else 0)
        uniform('alphaCutoff',it.get('alpha_cutoff',.1),True)
        uniform('roughnessValue',cfg.get('roughness',.55),True);uniform('metallicValue',cfg.get('metallic',0),True)
        uniform('ambientValue',.32 if self.mode=='hangar' else .48,True);uniform('diagnostic',getattr(self,'diagnostic',0))
        glActiveTexture(GL_TEXTURE0);return True
    def set_items(self,items):
        # item: id, positions Nx3, normals Nx3, uvs Nx2, indices Mx3,
        # matrix 4x4, color RGB, texture optional path, visible, empty
        if not shiboken6.isValid(self):
            return
        self._source_items=list(items)
        self.items=[dict(item,matrix=np.asarray(self.preview_transforms[item['id']])@item['matrix'])
                    if item['id'] in self.preview_transforms else item for item in self._source_items]
        self.update()
    def set_preview_transforms(self,mapping):
        """Apply transient world deltas to source matrices, never to prior previews."""
        self.preview_transforms={uid:np.array(matrix,dtype=float,copy=True) for uid,matrix in mapping.items()}
        self.set_items(self._source_items)
    def frame_all(self, items=None):
        if not shiboken6.isValid(self):
            return
        bounds=[]
        for it in self.items if items is None else items:
            if not it.get('visible',True) or it.get('empty'): continue
            p=it['positions']; m=it['matrix']
            if len(p):
                lo=p.min(0); hi=p.max(0)
                corners=np.array([[x,y,z,1] for x in (lo[0],hi[0]) for y in (lo[1],hi[1]) for z in (lo[2],hi[2])])
                bounds.extend((corners@m.T)[:,:3])
        if bounds:
            b=np.array(bounds); self.center=(b.min(0)+b.max(0))/2
            self.distance=max(float(np.linalg.norm(b.max(0)-b.min(0)))*1.3,.2)
        self.update()
    def _texture(self,path,origin='obj_bottom_left'):
        if not path:return 0
        flip=origin!='d3d_top_left'
        key=(str(path),origin,flip)
        if key in self.textures:return self.textures[key]
        try:
            with Image.open(path) as source:image=source.convert('RGBA')
            image.thumbnail((2048,2048))
            # Native UVs already address DDS top rows. OBJ retains its GL flip.
            if flip:image=image.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
            tid=glGenTextures(1); glBindTexture(GL_TEXTURE_2D,tid)
            glTexParameteri(GL_TEXTURE_2D,GL_TEXTURE_MIN_FILTER,GL_LINEAR)
            glTexParameteri(GL_TEXTURE_2D,GL_TEXTURE_MAG_FILTER,GL_LINEAR)
            glTexImage2D(GL_TEXTURE_2D,0,GL_RGBA,image.width,image.height,0,GL_RGBA,GL_UNSIGNED_BYTE,image.tobytes())
            self.textures[key]=tid; return tid
        except Exception as e:
            self.errors.append(f'{path}: {e}'); self.textures[key]=0; return 0
    def _layout_navigation(self):
        if not hasattr(self,'navigation_buttons'):return
        # Keep the gizmo as a sibling of the GL widget, never a child of it:
        # a QWidget parented to a QOpenGLWidget is composited inside the GL
        # surface and its QPainter calls abort with "none_dealloc" when the
        # modal wizard's second GL context is current.  Reparent (once the
        # Viewport has a real parent) and position relative to that parent.
        parent=self.parent()
        navigator = getattr(self, 'axis_navigator', None)
        if shiboken6.isValid(navigator):
            if parent is not None and navigator.parent() is not parent:
                navigator.setParent(parent)
            navigator.move(self.pos().x()+max(4,self.width()-254), self.pos().y()+6)
        # Same for the navigation buttons: keep them as siblings, not children
        # of the GL widget.
        if parent is not None:
            for button in self.navigation_buttons.values():
                if shiboken6.isValid(button) and button.parent() is not parent:
                    button.setParent(parent)
        x=max(4,self.width()-158)
        for index,name in enumerate(('right','left','top','bottom','front','back')):
            button = self.navigation_buttons.get(name)
            if shiboken6.isValid(button):
                button.setGeometry(self.pos().x()+x+(index%2)*50,self.pos().y()+8+(index//2)*27,48,25)
        button = self.navigation_buttons.get('projection')
        if shiboken6.isValid(button):
            button.setGeometry(self.pos().x()+x+102,self.pos().y()+8,48,79)
    def resizeEvent(self,event):
        if not shiboken6.isValid(self):
            return
        super().resizeEvent(event);self._layout_navigation()
    def set_axis_view(self,name):
        """Y-up axis views; front is +Z, right +X, and top exactly +Y."""
        self.yaw,self.pitch={'front':(0.,0.),'back':(180.,0.),'right':(90.,0.),
                             'left':(-90.,0.),'top':(0.,90.),'bottom':(0.,-90.)}[name]
        self.ortho=True;self._navigation_changed()
    def toggle_projection(self,checked=False):
        self.ortho=not self.ortho;self._navigation_changed()
    def orbit_camera(self,yaw=0.,pitch=0.):
        self.yaw=(self.yaw+yaw)%360.;self.pitch=max(-90.,min(90.,self.pitch+pitch))
        self._navigation_changed()
    def _navigation_changed(self):
        if not shiboken6.isValid(self):
            return
        # Only touch the projection button when the label actually changes;
        # this runs on every mouse move and setText is a void-returning
        # shiboken call that decrefs Py_None (see _none_guard).
        text = 'Ortho' if self.ortho else 'Persp'
        if getattr(self, '_projection_text', None) != text:
            self._projection_text = text
            # The navigation buttons are siblings of the GL widget now, so
            # they have an independent lifetime; a dead button wrapper
            # aborts on setText with "none_dealloc".
            button = self.navigation_buttons.get('projection')
            if shiboken6.isValid(button):
                button.setText(text)
        if shiboken6.isValid(getattr(self, 'axis_navigator', None)):
            self.axis_navigator.update()
        self.update()
    def camera_basis(self):
        """Eye, forward, right, up shared by GL, projection, and picking.

        The yaw tangent remains nonparallel at either exact Y pole, unlike
        cross(forward, world_up). Top screen-up is -Z; bottom screen-up is +Z.
        """
        a=math.radians(self.yaw);b=math.radians(self.pitch)
        backward=np.array([math.sin(a)*math.cos(b),math.sin(b),math.cos(a)*math.cos(b)])
        backward[np.abs(backward)<1e-15]=0.
        right=np.array([math.cos(a),0.,-math.sin(a)])
        up=np.cross(backward,right)
        return self.center+self.distance*backward,-backward,right,up
    def _clip_planes(self):
        return (.001 if self.ortho else max(.001,self.distance/10000),max(1000.,self.distance*100))
    def _project(self,point):
        """World point to logical widget x/y and OpenGL [0,1] depth."""
        eye,forward,right,up=self.camera_basis();relative=np.asarray(point)-eye
        z=float(relative@forward);w=max(self.width(),1);h=max(self.height(),1)
        half=self.distance*.4 if self.ortho else z*math.tan(math.radians(21.))
        if abs(half)<1e-15:half=1e-15
        near,far=self._clip_planes()
        depth=(z-near)/(far-near) if self.ortho else (far/(far-near)-far*near/((far-near)*z) if z else -math.inf)
        return np.array([w/2+(relative@right)*h/(2*half),h/2-(relative@up)*h/(2*half),depth])
    def _ray(self,x,y):
        """Near-plane world origin and unit direction for a logical pixel."""
        eye,forward,right,up=self.camera_basis();w=max(self.width(),1);h=max(self.height(),1)
        near,_=self._clip_planes();half=self.distance*.4 if self.ortho else near*math.tan(math.radians(21.))
        offset=right*((2*x-w)/h*half)+up*((h-2*y)/h*half)
        origin=eye+forward*near+offset
        direction=forward if self.ortho else origin-eye
        return origin,direction/np.linalg.norm(direction)
    def _camera(self):
        w=max(self.width(),1);h=max(self.height(),1);ratio=self.devicePixelRatioF()
        glViewport(0,0,round(w*ratio),round(h*ratio));glMatrixMode(GL_PROJECTION);glLoadIdentity()
        near,far=self._clip_planes()
        if self.ortho:
            s=self.distance*.4;glOrtho(-s*w/h,s*w/h,-s,s,near,far)
        else:gluPerspective(42.,w/h,near,far)
        glMatrixMode(GL_MODELVIEW);glLoadIdentity()
        eye,forward,right,up=self.camera_basis()
        gluLookAt(*eye,*(eye+forward),*up)
    def paintGL(self):
        if not shiboken6.isValid(self):
            return
        bg=(.10,.115,.14,1) if self.mode=='hangar' else (.29,.36,.42,1)
        glClearColor(*bg); glClear(GL_COLOR_BUFFER_BIT|GL_DEPTH_BUFFER_BIT); self._camera()
        glDisable(GL_LIGHTING); glDisable(GL_TEXTURE_2D)
        glColor3f(.23,.26,.29); glBegin(GL_LINES)
        for k in range(-20,21):
            glVertex3f(k,0,-20);glVertex3f(k,0,20);glVertex3f(-20,0,k);glVertex3f(20,0,k)
        glEnd(); self._axes(np.eye(4),1.5)
        ghosts = [it for it in self.items if it.get('reference_opacity') and it.get('visible', True) and not it.get('empty')]
        if ghosts:
            self._draw_references(ghosts)
        glEnable(GL_LIGHTING)
        glLightfv(GL_LIGHT0,GL_POSITION,(5,10,7,0))
        ambient=.32 if self.mode=='hangar' else .48
        glLightModelfv(GL_LIGHT_MODEL_AMBIENT,(ambient,ambient,ambient,1))
        for it in self.items:
            if not it.get('visible',True):continue
            if it.get('empty') or it.get('reference_opacity'):continue
            if it.get('solid_color'):glDisable(GL_LIGHTING)
            glPushMatrix();glMultMatrixf(np.asarray(it['matrix'].T,dtype=np.float32))
            tex=self._texture(it.get('texture'),texture_origin(it))
            if tex and not self.wire:
                glEnable(GL_TEXTURE_2D);glBindTexture(GL_TEXTURE_2D,tex)
            else:glDisable(GL_TEXTURE_2D)
            glColor3f(*it.get('color',(.65,.67,.59)))
            glDisable(GL_ALPHA_TEST)
            glPolygonMode(GL_FRONT_AND_BACK,GL_LINE if self.wire else GL_FILL)
            self.material_shader(it)
            self._draw(it)
            glUseProgram(0)
            for unit in range(4):
                glActiveTexture(GL_TEXTURE0+unit);glBindTexture(GL_TEXTURE_2D,0);glDisable(GL_TEXTURE_2D)
            glActiveTexture(GL_TEXTURE0)
            glPolygonMode(GL_FRONT_AND_BACK,GL_FILL);glPopMatrix()
            if it.get('solid_color'):glEnable(GL_LIGHTING)
        # Selection is a separate overlay pass, after all normal materials and depth are complete.
        self.last_outline_ids=[]
        glPushAttrib(GL_ALL_ATTRIB_BITS);glPushClientAttrib(GL_CLIENT_VERTEX_ARRAY_BIT)
        try:
            glUseProgram(0)
            for unit in range(4):
                glActiveTexture(GL_TEXTURE0+unit);glDisable(GL_TEXTURE_2D);glBindTexture(GL_TEXTURE_2D,0)
            glActiveTexture(GL_TEXTURE0);glDisable(GL_LIGHTING);glDisable(GL_COLOR_MATERIAL)
            glDisable(GL_BLEND);glDisable(GL_ALPHA_TEST);glEnable(GL_DEPTH_TEST);glDepthMask(GL_FALSE)
            glPolygonMode(GL_FRONT_AND_BACK,GL_FILL)
            for it in self.items:
                if it['id'] not in self.selected or it.get('empty') or not it.get('visible',True):continue
                glPushMatrix()
                try:
                    glMultMatrixf(np.asarray(it['matrix'].T,dtype=np.float32))
                    glColor3f(*self.selection_color(it['id']));self._draw_outline(it);self.last_outline_ids.append(it['id'])
                finally:glPopMatrix()
        finally:
            glPopClientAttrib();glPopAttrib()
        glDisable(GL_TEXTURE_2D);glDisable(GL_LIGHTING)
        glDisable(GL_DEPTH_TEST)
        for it in self.items:
            if it.get('empty') and it.get('visible',True):self._draw_pivot(it)
        glEnable(GL_DEPTH_TEST)
        gizmo=self.gizmo_data()
        if gizmo:
            uid,origin,axes,size=gizmo
            glDisable(GL_DEPTH_TEST);glLineWidth(4);glBegin(GL_LINES)
            for axis,color in zip(axes,[(1,.2,.2),(.2,1,.2),(.3,.5,1)]):
                glColor3f(*color);glVertex3dv(origin);glVertex3dv(origin+axis*size)
            glEnd();glPointSize(9);glBegin(GL_POINTS)
            for axis,color in zip(axes,[(1,.2,.2),(.2,1,.2),(.3,.5,1)]):glColor3f(*color);glVertex3dv(origin+axis*size)
            glEnd();glPointSize(1);glLineWidth(1);glEnable(GL_DEPTH_TEST)
        self._draw_item_labels()
    def _draw_item_labels(self):
        labeled = [it for it in self.items if it.get('viewport_label') and it.get('visible', True)]
        if not labeled:
            return
        model = glGetDoublev(GL_MODELVIEW_MATRIX)
        projection = glGetDoublev(GL_PROJECTION_MATRIX)
        viewport = glGetIntegerv(GL_VIEWPORT)
        ratio = self.devicePixelRatioF()
        anchors = []
        for item in labeled:
            x, y, depth = gluProject(*item['matrix'][:3, 3], model, projection, viewport)
            point = QPointF(x / ratio, self.height() - y / ratio)
            if 0 <= depth <= 1 and self.rect().contains(point.toPoint()):
                anchors.append((item, point))
        if not anchors:
            return
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            font = painter.font()
            font.setBold(True)
            painter.setFont(font)
            metrics = painter.fontMetrics()
            placed = []
            for item, anchor in anchors:
                text = item['viewport_label']
                width, height = metrics.horizontalAdvance(text) + 16, metrics.height() + 6
                x = max(4., min(anchor.x() - width / 2, self.width() - width - 4))
                top = anchor.y() - height - 16
                for lane in range(len(anchors) + 1):
                    offsets = (-lane, lane) if lane else (0,)
                    candidates = [QRectF(x, max(4., min(top + offset * (height + 4), self.height() - height - 4)),
                                         width, height) for offset in offsets]
                    free = next((rect for rect in candidates
                                 if not any(rect.intersects(other.adjusted(-3, -3, 3, 3)) for other in placed)), None)
                    if free is not None:
                        break
                rect = free if free is not None else candidates[0]
                placed.append(rect)
                color = QColor.fromRgbF(*item['color'])
                painter.setPen(QPen(color, 1.5))
                painter.drawLine(anchor, rect.center())
                painter.setBrush(QColor(17, 22, 31, 240))
                painter.drawRoundedRect(rect, 4, 4)
                painter.setPen(QColor(249, 250, 255))
                painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
        finally:
            painter.end()
    def _draw_references(self, items):
        # Keep the nearest shell surface so overlapping panels do not stack opacity.
        glPushAttrib(GL_ALL_ATTRIB_BITS)
        try:
            glUseProgram(0);glDisable(GL_LIGHTING);glDisable(GL_TEXTURE_2D)
            glDisable(GL_BLEND);glEnable(GL_DEPTH_TEST);glDepthMask(GL_TRUE)
            glDepthFunc(GL_LESS);glColorMask(False,False,False,False)
            def draw(it):
                glPushMatrix()
                try:
                    glMultMatrixf(np.asarray(it['matrix'].T,dtype=np.float32));self._draw(it)
                finally:glPopMatrix()
            for it in items:draw(it)
            glColorMask(True,True,True,True);glDepthFunc(GL_EQUAL);glDepthMask(GL_FALSE)
            glEnable(GL_BLEND);glBlendFunc(GL_SRC_ALPHA,GL_ONE_MINUS_SRC_ALPHA)
            for it in items:
                glColor4f(*it.get('color',(.72,.79,.86)),it['reference_opacity']);draw(it)
            glDisable(GL_BLEND);glDepthFunc(GL_LEQUAL)
            for it in items:
                if not it.get('reference_outline'):
                    continue
                glPushMatrix()
                try:
                    glMultMatrixf(np.asarray(it['matrix'].T,dtype=np.float32))
                    glColor3f(*it['reference_outline'])
                    self._draw_outline(it)
                finally:glPopMatrix()
            glDepthMask(GL_TRUE);glClear(GL_DEPTH_BUFFER_BIT)
        finally:glPopAttrib()
    def selection_color(self,uid):
        return (1.,.82,.34) if uid==self.active else (.75,.32,.065)
    def _draw_outline(self,it):
        positions=it['positions'];triangles=it['indices'];key=(id(positions),id(triangles))
        if key not in self._outline_cache:
            vertices,inverse=np.unique(positions,axis=0,return_inverse=True);faces=inverse[triangles]
            points=vertices[faces];normals=np.cross(points[:,1]-points[:,0],points[:,2]-points[:,0]);centers=points.mean(axis=1)
            edges=np.sort(np.concatenate([faces[:,[0,1]],faces[:,[1,2]],faces[:,[2,0]]]),axis=1)
            owners=np.tile(np.arange(len(faces)),3);unique,first,groups,counts=np.unique(edges,axis=0,return_index=True,return_inverse=True,return_counts=True)
            last=np.zeros(len(unique),dtype=int);np.maximum.at(last,groups,np.arange(len(edges)))
            self._outline_cache[key]=(vertices,normals,centers,unique,owners[first],owners[last],counts)
        vertices,normals,centers,edges,first,last,counts=self._outline_cache[key]
        a=math.radians(self.yaw);b=math.radians(self.pitch)
        eye=self.center+self.distance*np.array([math.sin(a)*math.cos(b),math.sin(b),math.cos(a)*math.cos(b)])
        eye=(np.linalg.inv(it['matrix'])@np.r_[eye,1])[:3]
        facing=np.einsum('ij,ij->i',normals,eye-centers)>0
        lines=np.ascontiguousarray(edges[(counts==1)|(facing[first]!=facing[last])],dtype=np.uint32)
        if not lines.size:return
        glLineWidth(3 if it['id']==self.active else 2);glDepthRange(0,.9998)
        buffer=np.ascontiguousarray(vertices,dtype=np.float32)
        glEnableClientState(GL_VERTEX_ARRAY);glVertexPointer(3,GL_FLOAT,0,buffer)
        glDrawElements(GL_LINES,lines.size,GL_UNSIGNED_INT,lines);glDisableClientState(GL_VERTEX_ARRAY)
        glDepthRange(0,1);glLineWidth(1)
    def _draw_pivot(self,it):
        glPushMatrix();glMultMatrixf(np.asarray(it['matrix'].T,dtype=np.float32))
        selected=it['id'] in self.selected;glLineWidth(3 if it['id']==self.active else 2)
        for axis,color in zip('XYZ',[(1,.2,.2),(.2,1,.2),(.3,.5,1)]):
            if axis not in it.get('pivot_axes',list('XYZ')):continue
            glColor3f(*(self.selection_color(it['id']) if selected else color));index='XYZ'.index(axis)
            glBegin(GL_LINE_LOOP)
            for angle in np.linspace(0,2*math.pi,49)[:-1]:
                point=np.zeros(3);point[(index+1)%3]=.35*math.cos(angle);point[(index+2)%3]=.35*math.sin(angle);glVertex3dv(point)
            glEnd();glBegin(GL_LINES);point=np.eye(3)[index]*.45;glVertex3dv(-point);glVertex3dv(point);glEnd()
        glPointSize(7);glBegin(GL_POINTS);glColor3f(*(self.selection_color(it['id']) if selected else (.8,.8,.8)));glVertex3f(0,0,0);glEnd()
        glPointSize(1);glLineWidth(1);glPopMatrix()
    def gizmo_data(self):
        if not self.gizmo_enabled or len(self.selected)!=1:return None
        selected=next((it for it in self.items if it['id'] in self.selected and it.get('visible',True)),None)
        if selected is None:return None
        matrix=selected['matrix'];axes=np.eye(3)
        if self.gizmo_local:
            axes=matrix[:3,:3].T.copy();axes/=np.maximum(np.linalg.norm(axes,axis=1,keepdims=True),1e-12)
        return selected['id'],matrix[:3,3].copy(),axes,max(self.distance*.12,.03)
    def hit_gizmo(self,x,y):
        data=self.gizmo_data()
        if not data:return None
        uid,origin,axes,size=data
        def project(point):return self._project(point)[:2]
        start=project(origin);mouse=np.array([x,y]);best=None;best_distance=10
        for axis in axes:
            end=project(origin+axis*size);vector=end-start;length=np.linalg.norm(vector)
            if length<12:continue
            amount=float(np.dot(mouse-start,vector)/(length*length));near=start+np.clip(amount,0,1)*vector;distance=np.linalg.norm(mouse-near)
            if .15<=amount<=1.15 and distance<best_distance:
                best_distance=distance;best=(uid,origin,axis,size,vector,np.array([x,y]))
        return best
    def _draw(self,it):
        p=np.ascontiguousarray(it['positions'],dtype=np.float32)
        n=np.ascontiguousarray(it['normals'],dtype=np.float32)
        uv=np.ascontiguousarray(it['uvs'],dtype=np.float32)
        idx=np.ascontiguousarray(it['indices'],dtype=np.uint32)
        glEnableClientState(GL_VERTEX_ARRAY);glEnableClientState(GL_NORMAL_ARRAY);glEnableClientState(GL_TEXTURE_COORD_ARRAY)
        glVertexPointer(3,GL_FLOAT,0,p);glNormalPointer(GL_FLOAT,0,n);glTexCoordPointer(2,GL_FLOAT,0,uv)
        glDrawElements(GL_TRIANGLES,idx.size,GL_UNSIGNED_INT,idx)
        glDisableClientState(GL_VERTEX_ARRAY);glDisableClientState(GL_NORMAL_ARRAY);glDisableClientState(GL_TEXTURE_COORD_ARRAY)
    def _axes(self,m,size):
        glPushMatrix();glMultMatrixf(np.asarray(m.T,dtype=np.float32));glLineWidth(2)
        glBegin(GL_LINES)
        for color,end in [((1,.2,.2),(size,0,0)),((.2,1,.2),(0,size,0)),((.3,.5,1),(0,0,size))]:
            glColor3f(*color);glVertex3f(0,0,0);glVertex3f(*end)
        glEnd();glLineWidth(1);glPopMatrix()
    def begin_transform(self,mode,pivot):
        from PySide6.QtGui import QCursor
        start=self.mapFromGlobal(QCursor.pos())
        self.makeCurrent();self._camera()
        model=glGetDoublev(GL_MODELVIEW_MATRIX);proj=glGetDoublev(GL_PROJECTION_MATRIX);vp=glGetIntegerv(GL_VIEWPORT)
        ratio=self.devicePixelRatioF()
        def project(point):
            x,y,z=gluProject(*point,model,proj,vp)
            return np.array([x/ratio,self.height()-y/ratio])
        origin=project(pivot);basis=np.array([project(pivot+axis)-origin for axis in np.eye(3)])
        from OpenGL.GLU import gluUnProject
        depth=gluProject(*pivot,model,proj,vp)[2]
        base=np.array(gluUnProject(start.x()*ratio,(self.height()-start.y())*ratio,depth,model,proj,vp))
        right=np.array(gluUnProject((start.x()+1)*ratio,(self.height()-start.y())*ratio,depth,model,proj,vp))-base
        down=np.array(gluUnProject(start.x()*ratio,(self.height()-start.y()-1)*ratio,depth,model,proj,vp))-base
        view=np.cross(right,-down);view/=np.linalg.norm(view)
        self.doneCurrent()
        local_axes=np.eye(3)
        if self.allow_local_rotation:
            active=next((item for item in self.items if item['id']==self.active),None)
            if active is not None:
                axes=np.asarray(active['matrix'],dtype=float)[:3,:3].T.copy()
                lengths=np.linalg.norm(axes,axis=1)
                if np.isfinite(axes).all() and np.all(lengths>1e-10):
                    local_axes=axes/lengths[:,None]
        self.modal_transform={'mode':mode,'axis':None,'space':'world','local_axes':local_axes,'start':np.array([start.x(),start.y()]),'cursor':np.array([start.x(),start.y()]),'origin':origin,'basis':basis,'right':right,'down':down,'view':view,'text':''}
        self.setFocus();self.update_modal()
    def update_modal(self):
        state=self.modal_transform
        if state is None:return
        delta=state['cursor']-state['start'];axis=state['axis'];text=state['text'];numeric=None
        try:numeric=float(text) if text else None
        except ValueError:pass
        if state['mode']=='S':
            # Horizontal drag is the ratio; a typed number is the literal factor.
            factor=numeric if numeric is not None else max(.01,1.+delta[0]*.005)
            payload={'mode':'S','factor':factor}
        elif state['mode']=='G':
            if axis is None:
                value=state['right']*delta[0]+state['down']*delta[1]
                if numeric is not None:
                    length=np.linalg.norm(value);value=(value/length if length>1e-10 else state['right']/np.linalg.norm(state['right']))*numeric
            else:
                screen_axis=state['basis'][axis];length=float(screen_axis@screen_axis)
                amount=float(delta@screen_axis)/length if length>1 else -delta[1]*self.distance*.0015
                value=np.eye(3)[axis]*(numeric if numeric is not None else amount)
            payload={'mode':'G','axis':axis,'translation':value}
        else:
            a=state['start']-state['origin'];b=state['cursor']-state['origin']
            degrees=math.degrees(math.atan2(a[0]*b[1]-a[1]*b[0],a@b)) if min(np.linalg.norm(a),np.linalg.norm(b))>8 else delta[0]*.5
            local=state.get('space')=='local' and self.allow_local_rotation
            vector=state['view'] if axis is None else (state.get('local_axes',np.eye(3))[axis] if local else np.eye(3)[axis])
            degrees*=-1 if axis is None or vector@state['view']>=0 else 1
            payload={'mode':'R','axis':axis,'space':'local' if local else 'world','vector':vector,'degrees':numeric if numeric is not None else degrees}
        payload['text']=text;self.transform_updated.emit(payload)
    def finish_transform(self,confirm):
        self.modal_transform=None;self.transform_finished.emit(confirm);self.update()
    def mousePressEvent(self,e):
        if not shiboken6.isValid(self):
            return
        self.setFocus()
        if self.modal_transform is not None:
            if e.button() in (Qt.MouseButton.LeftButton,Qt.MouseButton.RightButton):
                self._modal_release=True;self.finish_transform(e.button()==Qt.MouseButton.LeftButton)
            return
        self.last=e.position(); self.press=e.position()
        if e.button()==Qt.MouseButton.LeftButton:
            self.drag_axis=None if e.modifiers() & Qt.KeyboardModifier.ShiftModifier else self.hit_gizmo(e.position().x(),e.position().y())
            if self.drag_axis:self.drag_started.emit(self.drag_axis[0])
    def mouseMoveEvent(self,e):
        if not shiboken6.isValid(self):
            return
        if self.modal_transform is not None:
            self.modal_transform['cursor']=np.array([e.position().x(),e.position().y()]);self.update_modal();return
        if self.last is None:return
        if self.drag_axis and e.buttons() & Qt.MouseButton.LeftButton:
            uid,origin,axis,size,vector,start=self.drag_axis
            delta=np.array([e.position().x(),e.position().y()])-start
            distance=float(np.dot(delta,vector)/np.dot(vector,vector))*size
            if e.modifiers() & Qt.KeyboardModifier.ControlModifier:distance=round(distance/.01)*.01
            self.translated.emit(uid,(origin+axis*distance).tolist());return
        d=e.position()-self.last;self.last=e.position()
        if e.buttons() & (Qt.MouseButton.RightButton|Qt.MouseButton.MiddleButton):
            if e.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                _,_,right,up=self.camera_basis();self.center+=(-right*d.x()+up*d.y())*self.distance*.0015
            else:self.orbit_camera(-d.x()*.4,d.y()*.4)
            self.update()
    def mouseReleaseEvent(self,e):
        if not shiboken6.isValid(self):
            return
        if getattr(self,'_modal_release',False):self._modal_release=False;return
        if self.modal_transform is not None:return
        if e.button()==Qt.MouseButton.RightButton and (e.position()-self.press).manhattanLength()<4:
            self.context_requested.emit(e.globalPosition().toPoint());return
        if e.button()==Qt.MouseButton.LeftButton and self.drag_axis:
            uid=self.drag_axis[0];self.drag_axis=None;self.drag_finished.emit(uid);return
        if e.button()==Qt.MouseButton.LeftButton and (e.position()-self.press).manhattanLength()<4:
            self.pick_at(e.position().x(),e.position().y(),bool(e.modifiers() & Qt.KeyboardModifier.ShiftModifier))
    def is_selectable(self,uid):
        return not self.selection_locked or self.selectable_ids is None or uid in self.selectable_ids
    def pick_at(self,x,y,extend=False):
        # Ray/AABB shortlist followed by exact triangles, not center-distance selection.
        near,direction=self._ray(x,y)
        closest=float('inf');chosen=None
        for it in self.items:
            if not it.get('visible',True) or it.get('empty') or it.get('reference_opacity') or not self.is_selectable(it['id']):continue
            try: inv=np.linalg.inv(it['matrix'])
            except np.linalg.LinAlgError:continue
            o=(inv@np.append(near,1))[:3];d=(inv@np.append(direction,0))[:3]
            p=it['positions'];tri=p[it['indices']]
            if not len(tri):continue
            e1=tri[:,1]-tri[:,0];e2=tri[:,2]-tri[:,0]
            h=np.cross(np.broadcast_to(d,e2.shape),e2);det=np.einsum('ij,ij->i',e1,h)
            good=np.abs(det)>1e-10;safe=np.where(good,det,1)
            s=o-tri[:,0];u=np.einsum('ij,ij->i',s,h)/safe
            q=np.cross(s,e1);v=(q@d)/safe;t=np.einsum('ij,ij->i',e2,q)/safe
            good &= (u>=0)&(v>=0)&(u+v<=1)&(t>0)
            if good.any():
                dist=float(t[good].min())
                if dist<closest:closest=dist;chosen=it['id']
        empty_distance=10.
        empties=[it for it in self.items if it.get('empty') and it.get('visible',True) and self.is_selectable(it['id'])]
        if empties:
            self.makeCurrent();self._camera()
            model=glGetDoublev(GL_MODELVIEW_MATRIX);proj=glGetDoublev(GL_PROJECTION_MATRIX)
            vp=glGetIntegerv(GL_VIEWPORT);ratio=self.devicePixelRatioF()
        for it in empties:
            points=[np.zeros(3)]
            for axis in it.get('pivot_axes',list('XYZ')):
                index='XYZ'.index(axis)
                for angle in np.linspace(0,2*math.pi,64):
                    point=np.zeros(3);point[(index+1)%3]=.35*math.cos(angle);point[(index+2)%3]=.35*math.sin(angle);points.append(point)
            local=np.c_[points,np.ones(len(points))];world=local@it['matrix'].T
            projected=np.array([gluProject(*point[:3],model,proj,vp) for point in world])
            visible=(projected[:,2]>=0)&(projected[:,2]<=1)
            screen=np.c_[projected[:,0]/ratio,self.height()-projected[:,1]/ratio]
            distance=np.linalg.norm(screen-np.array([x,y]),axis=1);distance[~visible]=np.inf
            if distance.min()<empty_distance:empty_distance=float(distance.min());chosen=it['id']
        if empties:self.doneCurrent()
        if chosen:(self.extended_picked if extend else self.picked).emit(chosen)
        elif not extend and not self.selection_locked:self.selection_cleared.emit()
    def wheelEvent(self,e):
        if not shiboken6.isValid(self):
            return
        self.distance=max(.02,self.distance*math.exp(-e.angleDelta().y()/120*.12));self.update()
    def keyPressEvent(self,e):
        if not shiboken6.isValid(self):
            return
        if self.modal_transform is not None:
            if e.isAutoRepeat():return
            key=e.key()
            if key in (Qt.Key.Key_Return,Qt.Key.Key_Enter,Qt.Key.Key_Escape):self.finish_transform(key!=Qt.Key.Key_Escape);return
            if key in (Qt.Key.Key_X,Qt.Key.Key_Y,Qt.Key.Key_Z):
                state=self.modal_transform
                axis={Qt.Key.Key_X:0,Qt.Key.Key_Y:1,Qt.Key.Key_Z:2}[key]
                repeated=state['axis']==axis and state['mode']=='R' and self.allow_local_rotation
                state['space']='local' if repeated and state.get('space','world')=='world' else 'world'
                state['axis']=axis
            elif key==Qt.Key.Key_Backspace:self.modal_transform['text']=self.modal_transform['text'][:-1]
            elif e.text() and all(c in '0123456789.-' for c in e.text()):self.modal_transform['text']+=e.text()
            self.update_modal();return
        modifiers=e.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
        if modifiers in (Qt.KeyboardModifier.NoModifier,Qt.KeyboardModifier.ControlModifier):
            key=e.key();reverse=bool(modifiers & Qt.KeyboardModifier.ControlModifier)
            views={Qt.Key.Key_1:('front','back'),Qt.Key.Key_3:('right','left'),Qt.Key.Key_7:('top','bottom')}
            if key in views:self.set_axis_view(views[key][int(reverse)]);e.accept();return
            if not reverse:
                orbits={Qt.Key.Key_2:(0.,-15.),Qt.Key.Key_4:(-15.,0.),Qt.Key.Key_6:(15.,0.),Qt.Key.Key_8:(0.,15.)}
                if key in orbits:self.orbit_camera(*orbits[key]);e.accept();return
                if key==Qt.Key.Key_5:self.toggle_projection();e.accept();return
        if e.key()==Qt.Key.Key_A and e.modifiers()==Qt.KeyboardModifier.ShiftModifier:
            self.add_requested.emit();return
        if e.key()==Qt.Key.Key_S and e.modifiers()==Qt.KeyboardModifier.NoModifier and self.allow_scale:
            self.transform_requested.emit('S');return
        if e.key() in (Qt.Key.Key_G,Qt.Key.Key_R) and e.modifiers()==Qt.KeyboardModifier.NoModifier:
            self.transform_requested.emit('G' if e.key()==Qt.Key.Key_G else 'R');return
        if e.key()==Qt.Key.Key_F:self.frame_all()
        else:super().keyPressEvent(e)
