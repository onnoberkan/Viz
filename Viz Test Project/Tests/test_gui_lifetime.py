"""Exercise widget-cycle cleanup with real Qt worker threads in disposable processes."""
import os
from pathlib import Path
import subprocess
import sys
import textwrap
import unittest


SOURCE=str(Path(__file__).resolve().parents[1]/'Source')


class GuiLifetimeTests(unittest.TestCase):
    def run_gui(self, code):
        environment={**os.environ,'QT_QPA_PLATFORM':'offscreen','PYTHONDONTWRITEBYTECODE':'1',
                     'VIZ_TEST_SUPPORT':'/private/tmp/viz-gc-test-unused',
                     'VIZ_TEST_RECORDINGS':'/private/tmp/viz-gc-test-unused-raw'}
        result=subprocess.run([sys.executable,'-B','-c',
            'import sys\nsys.path.insert(0,'+repr(SOURCE)+')\n'+textwrap.dedent(code)],
            capture_output=True,text=True,env=environment,timeout=20)
        self.assertEqual(result.returncode,0,result.stdout+'\n'+result.stderr)

    def test_viewer_installs_one_application_collector_before_worker_pools(self):
        self.run_gui('''
            import gc,threading
            from pathlib import Path
            from unittest.mock import patch
            from PySide6.QtWidgets import QApplication
            from PySide6.QtCore import QThread
            import alpha_viewer
            from gui_lifetime import install_gui_garbage_collection
            app=QApplication([])
            original_pool=alpha_viewer.QThreadPool
            created=[]
            def pool(parent):
                assert not gc.isenabled(), 'Worker pool created before disabling automatic GC'
                created.append(True)
                return original_pool(parent)
            with patch('alpha_viewer.QTimer.singleShot'), patch('alpha_viewer.QThreadPool',side_effect=pool):
                viewer=alpha_viewer.Viewer(Path('/private/tmp/viz-gc-test-unused-raw'))
            collector=install_gui_garbage_collection()
            assert len(created)==2
            assert collector is app._viz_gui_garbage_collector
            assert collector.timer.parent() is app
            assert collector.timer.thread()==app.thread()==QThread.currentThread()
            assert collector.timer.isActive() and collector.timer.interval()==1000
            errors=[]
            def wrong_thread():
                try:install_gui_garbage_collection()
                except RuntimeError:errors.append(True)
            worker=threading.Thread(target=wrong_thread);worker.start();worker.join(2)
            assert errors==[True]
            viewer.close()
            assert install_gui_garbage_collection() is collector and collector.timer.isActive()
        ''')

    def test_worker_allocations_and_navigation_collect_widget_cycles_only_on_gui(self):
        self.run_gui('''
            import gc,threading,time,weakref
            import numpy as np
            from PySide6.QtCore import QThreadPool
            from PySide6.QtWidgets import QApplication,QComboBox,QMenu,QWidget,QWidgetAction
            from alpha_viewer import Task
            from gui_lifetime import install_gui_garbage_collection
            app=QApplication([]);gui_ident=threading.get_ident()
            collector=install_gui_garbage_collection()
            collector.timer.setInterval(10)
            collections=[];finalized=[];worker_modes=[];results=[]
            def on_collection(phase,info):
                if phase=='start':collections.append(threading.get_ident())
            gc.callbacks.append(on_collection)
            def on_finalized():finalized.append(threading.get_ident())
            def allocate():
                worker_modes.append(gc.isenabled())
                values=np.arange(512,dtype=np.float64)
                expected=float(np.dot(values,values))
                for _ in range(100):
                    for _ in range(80):
                        cycle=[];cycle.append(cycle)
                    assert float(np.dot(values,values))==expected
                    time.sleep(.0005)
                return expected
            pool=QThreadPool();pool.setMaxThreadCount(2);tasks=[]
            for i in range(8):
                task=Task('stress',i,allocate)
                task.signals.done.connect(lambda key,rev,result,error:results.append((result,error)))
                tasks.append(task);pool.start(task)
            created=0;deadline=time.monotonic()+12
            while len(results)<8 and time.monotonic()<deadline:
                # Match the report: combo popup creation during menu/action cleanup.
                combo=QComboBox();combo.setSizeAdjustPolicy(QComboBox.AdjustToContents)
                combo.addItems(['one','two','three']);combo.setCurrentIndex(created%3)
                menu=QMenu();action=QWidgetAction(menu);action.setDefaultWidget(QWidget())
                menu.addAction(action);menu._cycle=menu;menu.combo=combo
                weakref.finalize(menu,on_finalized)
                del menu,action,combo
                created+=1;app.processEvents();time.sleep(.001)
            assert pool.waitForDone(2000)
            app.processEvents();gc.collect()
            assert len(results)==8, len(results)
            assert all(not error and value==44608256. for value,error in results), results
            assert worker_modes==[False]*8
            assert created>0 and finalized, 'Widget cycles were not exercised'
            assert collections and set(collections)=={gui_ident}, collections
            assert set(finalized)=={gui_ident}, finalized
            assert not gc.isenabled()
            gc.callbacks.remove(on_collection)
        ''')


if __name__=='__main__':unittest.main()
