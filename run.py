"""启动入口：python run.py [端口]"""
import os, sys
import uvicorn

if __name__ == '__main__':
    port = int(sys.argv[1]) if len(sys.argv) > 1 else int(os.environ.get('PORT', 8801))
    print(f'医案智控医疗智能体工作台：http://127.0.0.1:{port}/workbench')
    uvicorn.run('app.main:app', host='0.0.0.0', port=port, log_level='info')
