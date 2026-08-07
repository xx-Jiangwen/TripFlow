FROM elasticsearch:8.11.0
# 用户需自行下载 IK 分词插件 zip 后再启用：
# 1. 下载 https://github.com/medcl/elasticsearch-analysis-ik/releases/download/v8.11.0/elasticsearch-analysis-ik-8.11.0.zip
# 2. 将 zip 放至本 Dockerfile 同级目录
# 3. 取消下行注释，重新构建镜像
# RUN bin/elasticsearch-plugin install --batch file:///opt/ik.zip