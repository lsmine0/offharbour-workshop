"""Real-frame regression: selection must never tint unselected geometry."""
import json,sys,traceback
from pathlib import Path
import numpy as np
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QTimer,QPoint,Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from .app import Window,ROOT
from .viewport import configure_gl
from .core import Scene,Mesh,Node,Material

def main():
    configure_gl();app=QApplication([]);w=Window();w.resize(1500,950);w.show()
    result={'passed':False};out=ROOT/'artifacts'/'selection_audit';out.mkdir(parents=True,exist_ok=True)
    def run():
        try:
            scene=Scene();ids=[]
            for index,x in enumerate((-2.,0.,2.)):
                name='selection_probe_'+str(index)
                positions=np.array([[x-.65,.4,0],[x+.65,.4,0],[x+.65,1.6,0],[x-.65,1.6,0]],dtype=np.float32)
                normals=np.tile([0,0,1],(4,1)).astype(np.float32);uv=np.array([[0,0],[1,0],[1,1],[0,1]],dtype=np.float32)
                mesh=Mesh(name,name,positions,normals,uv,np.array([[0,1,2],[0,2,3]],dtype=np.uint32),name)
                scene.meshes[name]=mesh;scene.materials[name]=Material(name,diffuse=(.25,.45,.65))
                node=Node('Object '+str(index+1),mesh_id=name);scene.nodes[node.uuid]=node;ids.append(node.uuid)
            w.scene=scene;w.refresh();v=w.viewport;v.center=np.array([0.,1.,0.]);v.yaw=0;v.pitch=0;v.distance=8
            def frame(name):
                v.gizmo_enabled=False;v.repaint();QApplication.processEvents()
                image=v.grabFramebuffer().convertToFormat(QImage.Format.Format_RGBA8888)
                image.save(str(out/(name+'.png')))
                return np.frombuffer(image.constBits(),dtype=np.uint8).reshape(image.height(),image.bytesPerLine())[:,:image.width()*4].reshape(image.height(),image.width(),4).copy()
            baseline=frame('none');h,width=baseline.shape[:2]
            from OpenGL.GL import glGetDoublev,glGetIntegerv,GL_MODELVIEW_MATRIX,GL_PROJECTION_MATRIX,GL_VIEWPORT,glGetError,GL_NO_ERROR
            from OpenGL.GLU import gluProject
            v.makeCurrent();v._camera();m=glGetDoublev(GL_MODELVIEW_MATRIX);p=glGetDoublev(GL_PROJECTION_MATRIX);vp=glGetIntegerv(GL_VIEWPORT)
            bounds=[];clicks=[];ratio=v.devicePixelRatioF()
            for x in (-2.,0.,2.):
                projected=np.array([gluProject(a,b,0,m,p,vp) for a in (x-.65,x+.65) for b in (.4,1.6)])
                xy=np.c_[projected[:,0],h-projected[:,1]]
                lo=np.floor(xy.min(0)-8).astype(int);hi=np.ceil(xy.max(0)+9).astype(int)
                bounds.append((max(0,lo[0]),max(0,lo[1]),min(width,hi[0]),min(h,hi[1])))
                sx,sy,_=gluProject(x,1,0,m,p,vp);clicks.append(QPoint(round(sx/ratio),round(v.height()-sy/ratio)))
            v.doneCurrent()
            QTest.mouseClick(v,Qt.MouseButton.LeftButton,pos=clicks[0]);single=frame('single')
            assert w.selected_ids()==[ids[0]] and v.last_outline_ids==[ids[0]],'Single click selected extra objects'
            mask=np.zeros((h,width),dtype=bool);x0,y0,x1,y1=bounds[0];mask[y0:y1,x0:x1]=True
            changed=np.any(single!=baseline,axis=2)
            assert changed.any(),'Selected object has no visible outline'
            assert not changed[~mask].any(),'Single selection changed pixels outside selected object'
            QTest.mouseClick(v,Qt.MouseButton.LeftButton,Qt.KeyboardModifier.ShiftModifier,clicks[1]);multi=frame('multi')
            assert set(w.selected_ids())==set(ids[:2]) and set(v.last_outline_ids)==set(ids[:2]),'Multi outline ID mismatch'
            assert w.active_id()==ids[1]
            x0,y0,x1,y1=bounds[1];mask[y0:y1,x0:x1]=True;changed_multi=np.any(multi!=baseline,axis=2)
            assert not changed_multi[~mask].any(),'Multi selection altered third object or background'
            # Gold active and dark-orange secondary must both be present in captured pixels.
            bright=np.array(v.selection_color(ids[1]))*255;dark=np.array(v.selection_color(ids[0]))*255
            def color_present(color,box):
                a,b,c,d=box;pixels=multi[b:d,a:c,:3].astype(float)
                return bool((np.max(np.abs(pixels-color),axis=2)<4).any())
            assert color_present(bright,bounds[1]),'Active gold contour missing from framebuffer'
            assert color_present(dark,bounds[0]),'Secondary dark contour missing from framebuffer'
            QTest.mouseClick(v,Qt.MouseButton.LeftButton,pos=QPoint(10,10));cleared=frame('cleared')
            assert not w.selected_ids() and not v.last_outline_ids,'Blank click did not clear selected objects'
            assert np.array_equal(cleared,baseline),'Clearing selection did not restore the original material frame'
            v.makeCurrent();error=glGetError();v.doneCurrent();assert error==GL_NO_ERROR,error
            result.update(passed=True,single_outline_count=1,multi_outline_count=2,
                          unaffected_object_pixel_changes=0,cleared_matches_baseline=True,
                          actual_active_and_secondary_colors_verified=True,
                          single_changed_pixels=int(changed.sum()),multi_changed_pixels=int(changed_multi.sum()),pixel_ratio=ratio)
        except Exception:result['error']=traceback.format_exc()
        (out/'result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
        print(json.dumps(result,ensure_ascii=False));app.exit(0 if result['passed'] else 1)
    QTimer.singleShot(300,run);return app.exec()

if __name__=='__main__':sys.exit(main())
