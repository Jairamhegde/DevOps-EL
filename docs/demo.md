## start 
```bash
minikube start
minikube dashboard
minikube service lost-found
```

### Demo healing
- after creating new item, remove that pod manually using minikkube dashboard by deleting it
- wait for few seconds untill it automatically got created

## Demo Jenkins
```bash
docker compose -f jenkins/docker-compose.yml up -d
docker compose -f jenkins/docker-compose.yml up -d
open localhost:8081
username :admin
password : 9cbbcf2d724d428682c44907187d3c77
docker compose -f jenkins/docker-compose.yml down
```
### Demo autoscale
```bash
#in terminal 1
kubectl --context minikube get hpa lost-found --watch
#in terminal 2
kubectl --context minikube create deployment load-generator   --image=busybox:1.36 --replicas=3   -- /bin/sh -c "while true; do wget -q -O- http://lost-found/ >/dev/null; done"
#delete to demostrate scale down
kubectl --context minikube delete deployment load-generator
```








