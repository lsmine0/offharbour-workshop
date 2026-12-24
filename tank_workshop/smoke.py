"""Real Qt/OpenGL smoke test; exits nonzero for startup/scene failures."""
import sys,json,traceback
from pathlib import Path
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QTimer
from tank_workshop.app import Window,SAMPLE,ROOT
from tank_workshop.viewport import configure_gl

def main():
    configure_gl();app=QApplication([]);w=Window();w.show();result={'passed':False}
    def run():
        try:
            w.import_file(str(SAMPLE))
            assert len(w.scene.nodes)==103,len(w.scene.nodes)
            assert sum(len(m.indices) for m in w.scene.meshes.values())==247289
            first=next(iter(w.scene.nodes));w.pick(first)
            assert w.selected_ids()==[first]
            n=w.scene.nodes[first];w.snapshot();n.position=[1,2,3];w.refresh();w.undo()
            assert list(w.scene.nodes[first].position)==[0,0,0]
            import numpy as np
            from PySide6.QtCore import QPoint,Qt
            from PySide6.QtTest import QTest
            from OpenGL.GL import glGetDoublev,glGetIntegerv,GL_MODELVIEW_MATRIX,GL_PROJECTION_MATRIX,GL_VIEWPORT
            from OpenGL.GLU import gluProject
            w.viewport.repaint();w.viewport.makeCurrent();w.viewport._camera()
            gid,origin,axes,size=w.viewport.gizmo_data()
            m=glGetDoublev(GL_MODELVIEW_MATRIX);p=glGetDoublev(GL_PROJECTION_MATRIX);vp=glGetIntegerv(GL_VIEWPORT)
            x,y,z=gluProject(*(origin+axes[0]*size*.75),m,p,vp);ratio=w.viewport.devicePixelRatioF();w.viewport.doneCurrent()
            start=QPoint(round(x/ratio),round(w.viewport.height()-y/ratio))
            QTest.mousePress(w.viewport,Qt.MouseButton.LeftButton,Qt.KeyboardModifier.NoModifier,start)
            assert w.viewport.drag_axis is not None,'Translation handle not hit'
            QTest.mouseMove(w.viewport,start+QPoint(30,12),30)
            QTest.mouseRelease(w.viewport,Qt.MouseButton.LeftButton,Qt.KeyboardModifier.NoModifier,start+QPoint(30,12))
            assert np.linalg.norm(w.scene.nodes[first].position)>1e-5,'Gizmo did not move object'
            w.undo();assert np.linalg.norm(w.scene.nodes[first].position)<1e-8,'Gizmo undo failed'
            assert w.dirty and '* ' in w.windowTitle(),'Dirty title not set'
            # Blender-style parenting: select child, then parent; the last selection is the parent.
            ids=list(w.scene.nodes)[:2];child,parent=ids[0],ids[1]
            original_parent=w.scene.nodes[child].parent
            world_before=w.scene.world_matrix(child).copy()
            w.parent_to(parent)
            assert w.scene.nodes[child].parent==parent,'Parent not set'
            assert np.allclose(w.scene.world_matrix(child),world_before,atol=1e-9),'World transform changed'
            w.undo()
            assert w.scene.nodes[child].parent==original_parent,'Parent undo failed'
            # Real key events: G/X/1, R/Y/90, cancellation, and one-step undo.
            from .core import compose
            w.pick(first);baseline=compose(w.scene.nodes[first]).copy();count=len(w.history)
            QTest.keyClick(w.tree,Qt.Key.Key_G);QTest.keyClick(w.viewport,Qt.Key.Key_X)
            QTest.keyClicks(w.viewport,'1');QTest.keyClick(w.viewport,Qt.Key.Key_Return)
            assert np.allclose(w.scene.world_matrix(first)[:3,3],[1,0,0]),'G X numeric translation failed'
            assert len(w.history)==count+1,'G should create exactly one undo entry'
            w.undo();assert np.allclose(compose(w.scene.nodes[first]),baseline)
            QTest.keyClick(w.viewport,Qt.Key.Key_R);QTest.keyClick(w.viewport,Qt.Key.Key_Y)
            QTest.keyClicks(w.viewport,'90');QTest.keyClick(w.viewport,Qt.Key.Key_Return)
            assert np.allclose(w.scene.world_matrix(first)[:3,:3]@np.array([0,0,1]),[1,0,0],atol=1e-8),'R Y 90 failed'
            w.undo();assert np.allclose(compose(w.scene.nodes[first]),baseline)
            count=len(w.history);was_dirty=w.dirty
            QTest.keyClick(w.viewport,Qt.Key.Key_G);QTest.keyClick(w.viewport,Qt.Key.Key_Z)
            QTest.keyClicks(w.viewport,'-2.5');QTest.keyClick(w.viewport,Qt.Key.Key_Escape)
            assert np.allclose(compose(w.scene.nodes[first]),baseline),'Esc did not restore transform'
            assert len(w.history)==count and w.dirty==was_dirty,'Cancel changed undo or dirty state'
            for mode in (Qt.Key.Key_G,Qt.Key.Key_R):
                QTest.keyClick(w.viewport,mode)
                state=w.viewport.modal_transform;state['cursor']=state['start']+np.array([60.,20.]);w.viewport.update_modal()
                assert not np.allclose(compose(w.scene.nodes[first]),baseline),'Free mouse transform did not move'
                QTest.mouseClick(w.viewport,Qt.MouseButton.RightButton,pos=QPoint(100,100))
                assert np.allclose(compose(w.scene.nodes[first]),baseline),'Right click did not cancel'
            for index,key in enumerate((Qt.Key.Key_X,Qt.Key.Key_Y,Qt.Key.Key_Z)):
                QTest.keyClick(w.viewport,Qt.Key.Key_G);QTest.keyClick(w.viewport,key);QTest.keyClicks(w.viewport,'2')
                QTest.mouseClick(w.viewport,Qt.MouseButton.LeftButton,pos=QPoint(100,100))
                assert np.allclose(w.scene.world_matrix(first)[:3,3],np.eye(3)[index]*2),'G axis lock failed'
                w.undo()
                QTest.keyClick(w.viewport,Qt.Key.Key_R);QTest.keyClick(w.viewport,key);QTest.keyClicks(w.viewport,'90');QTest.keyClick(w.viewport,Qt.Key.Key_Return)
                expected=np.eye(3)[index]
                assert np.allclose(w.scene.world_matrix(first)[:3,:3]@expected,expected),'Rotation changed its own axis'
                assert not np.allclose(compose(w.scene.nodes[first]),baseline),'Rotation axis produced no change'
                w.undo()
            # Both parent and child selected: transform their hierarchy exactly once.
            parent_node=w.scene.add_empty('ShortcutParent');child_node=w.scene.add_empty('ShortcutChild',parent_node.uuid)
            parent_node.rotation=[0,45,0];child_node.position=[0,0,2];w.refresh()
            from PySide6.QtWidgets import QTreeWidgetItemIterator
            w.tree.clearSelection();iterator=QTreeWidgetItemIterator(w.tree)
            while iterator.value():
                item=iterator.value()
                if item.data(0,Qt.ItemDataRole.UserRole) in (parent_node.uuid,child_node.uuid):item.setSelected(True)
                iterator+=1
            child_before=w.scene.world_matrix(child_node.uuid).copy()
            QTest.keyClick(w.tree,Qt.Key.Key_G);QTest.keyClick(w.viewport,Qt.Key.Key_X);QTest.keyClicks(w.viewport,'1');QTest.keyClick(w.viewport,Qt.Key.Key_Return)
            assert np.allclose(w.scene.world_matrix(child_node.uuid)[:3,3],child_before[:3,3]+[1,0,0]),'Selected child transformed twice'
            w.undo();w.scene.nodes.pop(child_node.uuid);w.scene.nodes.pop(parent_node.uuid);w.refresh();w.pick(first)
            QTest.keyClick(w.tree,Qt.Key.Key_A,Qt.KeyboardModifier.ShiftModifier);QApplication.processEvents()
            assert w._add_menu.isVisible(),'Shift+A did not open Add menu'
            axis_menu=w._add_menu.actions()[0].menu();assert [a.data() for a in axis_menu.actions()]==['X','Y','Z','XYZ']
            axis_menu.actions()[0].trigger();w._add_menu.close();pivot_uid=w.active_id()
            assert w.scene.nodes[pivot_uid].settings['rotation_pivot']['axes']==['X']
            QTest.keyClick(w.viewport,Qt.Key.Key_G);QTest.keyClick(w.viewport,Qt.Key.Key_Y);QTest.keyClicks(w.viewport,'2');QTest.keyClick(w.viewport,Qt.Key.Key_Return)
            assert np.allclose(w.scene.world_matrix(pivot_uid)[:3,3],[0,2,0])
            w.pick(first)
            # Click the projected Empty origin with Shift (mesh selection must remain selected).
            w.viewport.repaint();w.viewport.makeCurrent();w.viewport._camera()
            model=glGetDoublev(GL_MODELVIEW_MATRIX);projection=glGetDoublev(GL_PROJECTION_MATRIX);view=glGetIntegerv(GL_VIEWPORT)
            x,y,z=gluProject(*w.scene.world_matrix(pivot_uid)[:3,3],model,projection,view);w.viewport.doneCurrent()
            point=QPoint(round(x/ratio),round(w.viewport.height()-y/ratio))
            QTest.mouseClick(w.viewport,Qt.MouseButton.LeftButton,Qt.KeyboardModifier.ShiftModifier,point)
            assert set(w.selected_ids())=={first,pivot_uid},'Shift viewport pick lost selected mesh'
            assert w.active_id()==pivot_uid and w.current().uuid==pivot_uid,'Last selected Empty is not active'
            assert w.viewport.selection_color(pivot_uid)[1]>w.viewport.selection_color(first)[1],'Active contour is not brighter'
            w.viewport.repaint()
            before=w.scene.world_matrix(first).copy();count=len(w.history)
            w.set_rotation_pivot('gun')
            assert w.scene.nodes[first].parent==pivot_uid and w.scene.nodes[pivot_uid].role=='gun'
            assert np.allclose(w.scene.world_matrix(first),before),'Binding moved mesh'
            assert len(w.history)==count+1,'Binding should be one undo step'
            w.undo();assert w.scene.nodes[first].parent is None and w.scene.nodes[pivot_uid].role=='empty'
            # Shift in the tree must add one object, never a whole range of intervening objects.
            w.pick(first);iterator=QTreeWidgetItemIterator(w.tree)
            while iterator.value():
                item=iterator.value()
                if item.data(0,Qt.ItemDataRole.UserRole)==pivot_uid:break
                iterator+=1
            w.tree.scrollToItem(item);QApplication.processEvents()
            QTest.mouseClick(w.tree.viewport(),Qt.MouseButton.LeftButton,Qt.KeyboardModifier.ShiftModifier,w.tree.visualItemRect(item).center())
            assert set(w.selected_ids())=={first,pivot_uid},'Shift tree selection selected a range'
            assert w.active_id()==pivot_uid
            w.scene.nodes.pop(pivot_uid);w.refresh();w.pick(first)
            second=list(w.scene.nodes)[1];w.pick(second,extend=True);w.viewport.repaint()
            assert w.viewport.selected=={first,second} and w.viewport.active==second,'Multi-selection render state mismatch'
            w.viewport.grabFramebuffer()
            assert set(w.viewport.last_outline_ids)=={first,second},'MarkV highlighted unselected objects'
            w.pick(first);w.viewport.grabFramebuffer()
            assert w.viewport.last_outline_ids==[first],'MarkV single-selection outline leaked'
            w.tree.clearSelection();w.viewport.grabFramebuffer()
            assert not w.viewport.last_outline_ids,'MarkV clear left outlines active'
            w.pick(first)
            probe=Window();probe.dirty=True;probe.force_close=True;probe.close()
            assert not probe.isVisible(),'Close with force flag did not accept'
            from PIL import Image
            from OpenGL.GL import glGetError,GL_NO_ERROR
            texture_dir=ROOT/'artifacts'/'smoke_textures';texture_dir.mkdir(parents=True,exist_ok=True)
            maps={}
            for slot,color in [('normal',(255,128,255,128)),('gmm',(40,150,0,255)),('ao',(0,180,0,255))]:
                path=texture_dir/(slot+'.png');Image.new('RGBA',(4,4),color).save(path);maps[slot]=str(path)
            w.scene.nodes[first].settings.update(material_maps=maps,material_settings={'normal_encoding':'ga','ao_channel':'G'})
            w.refresh_view();w.mode('battle');w.viewport.repaint()
            assert w.viewport.isValid(),'OpenGL context invalid'
            assert w.viewport.shader,'Material shader compile failed: '+w.viewport.shader_error
            for diagnostic in range(4):
                w.viewport.diagnostic=diagnostic;w.viewport.repaint()
                w.viewport.makeCurrent();error=glGetError();w.viewport.doneCurrent()
                assert error==GL_NO_ERROR,('OpenGL diagnostic error',diagnostic,error)
            w.viewport.diagnostic=0;w.tabs.setCurrentIndex(3);w.viewport.repaint()
            result.update(passed=True,nodes=len(w.scene.nodes),triangles=247289,opengl_valid=w.viewport.isValid(),material_shader=True,diagnostic_modes=4,pixel_ratio=w.viewport.devicePixelRatioF(),interaction_checks={'gr_axis_transform':True,'transform_cancel_undo':True,'shift_a_axis_menu':True,'empty_viewport_pick':True,'shift_additive_tree_selection':True,'active_selection_color':True,'bind_pivot_keep_world':True,'bind_pivot_undo':True})
            QTimer.singleShot(700,finish)
        except Exception:
            result['error']=traceback.format_exc();finish()
    def finish():
        out=ROOT/'artifacts';out.mkdir(exist_ok=True)
        w.grab().save(str(out/'workbench.png'))
        result['texture_errors']=w.viewport.errors
        (out/'gui_smoke.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
        print(json.dumps(result,ensure_ascii=False));app.exit(0 if result['passed'] else 1)
    QTimer.singleShot(200,run);return app.exec()
if __name__=='__main__':sys.exit(main())
