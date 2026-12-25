import os
import random
import re
import socket
import struct
import subprocess as sp
import time

class TouchBridge:
    def __init__(self):
        self.adb=['adb','-s',os.environ['ANDROID_SERIAL']]
        sizes=sp.check_output(self.adb+['shell','wm','size'],text=True,timeout=5)
        self.width,self.height=map(int,re.findall(r'(?:Physical|Override) size: (\d+)x(\d+)',sizes)[-1])
        jar=os.environ['ATLANTA_SCRCPY_SERVER']
        remote='/data/local/tmp/codex-scrcpy.jar'
        sp.run(self.adb+['push',jar,remote],check=True,stdout=sp.DEVNULL,stderr=sp.DEVNULL)
        scid=f'{os.getpid():08x}'
        self.port=sp.check_output(self.adb+['forward','tcp:0',f'localabstract:scrcpy_{scid}'],text=True).strip()
        self.process=sp.Popen(self.adb+['shell',f'CLASSPATH={remote}','app_process','/','com.genymobile.scrcpy.Server','5.0.1',f'scid={scid}','tunnel_forward=true','audio=false','video=false','send_device_meta=false','cleanup=false'], stdout=sp.DEVNULL)
        for _ in range(85):
            try:
                control=socket.create_connection(('127.0.0.1',int(self.port)),timeout=.75)
                if control.recv(1)==b'\0':
                    self.control=control
                    self.control.setsockopt(socket.IPPROTO_TCP,socket.TCP_NODELAY,1)
                    break
                control.close()
            except OSError:
                pass
            time.sleep(.04)
        else:
            self.close()
            raise RuntimeError('No Android touch connection')
    def tap(self):
        # Cluster contacts around a right thumb and stay clear of screen edges.
        x = round(self.width * random.triangular(.62, .89, .77))
        y = round(self.height * random.triangular(.60, .81, .73))
        pos = (x, y, self.width, self.height)
        down=struct.pack('>BBQiiHHHII',2,0,0,*pos,65535,0,0)
        up=struct.pack('>BBQiiHHHII',2,1,0,*pos,0,0,0)
        self.control.sendall(down+up)
    def close(self):
        if hasattr(self,'control'):
            self.control.close()
        self.process.terminate()
        sp.run(self.adb+['forward','--remove','tcp:'+self.port],stdout=sp.DEVNULL)
