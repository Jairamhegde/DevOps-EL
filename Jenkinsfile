pipeline {
    agent any

    options {
        timestamps()
        timeout(time: 30, unit: 'MINUTES')
        disableConcurrentBuilds()
        buildDiscarder(logRotator(numToKeepStr: '20'))
    }

    parameters {
        booleanParam(
            name: 'RUN_SECURITY_SCAN',
            defaultValue: true,
            description: 'Scan the built Docker image for HIGH/CRITICAL CVEs with Trivy.'
        )
        booleanParam(
            name: 'PUSH_TO_REGISTRY',
            defaultValue: false,
            description: 'Push the image to a registry (requires Jenkins credential ID: ghcr-credentials).'
        )
        string(
            name: 'REGISTRY',
            defaultValue: '',
            description: 'Container registry prefix, e.g. ghcr.io/jairamhegde (used when PUSH_TO_REGISTRY is enabled).'
        )
        booleanParam(
            name: 'DEPLOY_TO_K8S',
            defaultValue: true,
            description: 'Deploy the tested image to docker-desktop Kubernetes using Ansible.'
        )
        string(
            name: 'PORTAL_NAME',
            defaultValue: 'Campus Lost & Found',
            description: 'Portal title written into the Kubernetes ConfigMap.'
        )
        string(
            name: 'NAMESPACE',
            defaultValue: 'default',
            description: 'Target Kubernetes namespace.'
        )
    }

    environment {
        IMAGE_NAME            = 'lost-found'
        NOTIFIER_IMAGE_NAME   = 'lost-found-notifier'
        VENV_DIR              = '.ci-venv'
        CI_TOOLS_PYTHON       = '/opt/ci-tools/bin/python'
        POSTGRES_TEST_URL_TARGET = "${env.POSTGRES_TEST_URL ?: 'postgresql://lostfound:testpw@postgres-ci:5432/lostfound'}"
        APP_HEALTH_URL_TARGET = "${env.APP_HEALTH_URL ?: 'http://host.docker.internal:30080/health'}"
        TRIVY_IMAGE           = 'aquasec/trivy:0.77.0'
        DOCKER_BUILDKIT       = '1'
    }

    stages {
        stage('Checkout & Version') {
            steps {
                script {
                    def shortSha = sh(
                        script: 'git rev-parse --short=7 HEAD',
                        returnStdout: true
                    ).trim()
                    env.IMAGE_TAG = "sha-${shortSha}-b${env.BUILD_NUMBER}"

                    def reg = (params.REGISTRY ?: '').trim().toLowerCase()
                    env.REGISTRY_CLEAN = reg
                    env.IMAGE_REF = (params.PUSH_TO_REGISTRY && reg)
                        ? "${reg}/${env.IMAGE_NAME}:${env.IMAGE_TAG}"
                        : "${env.IMAGE_NAME}:${env.IMAGE_TAG}"
                    env.NOTIFIER_IMAGE_REF = (params.PUSH_TO_REGISTRY && reg)
                        ? "${reg}/${env.NOTIFIER_IMAGE_NAME}:${env.IMAGE_TAG}"
                        : "${env.NOTIFIER_IMAGE_NAME}:${env.IMAGE_TAG}"

                    echo "Build tag    : ${env.IMAGE_TAG}"
                    echo "Image ref    : ${env.IMAGE_REF}"
                    echo "Notifier ref : ${env.NOTIFIER_IMAGE_REF}"
                }
            }
        }

        stage('Install & Static Checks') {
            steps {
                sh '''#!/usr/bin/env bash
                    set -euo pipefail
                    mkdir -p reports
                    python3 -m venv "${VENV_DIR}"
                    "${VENV_DIR}/bin/pip" install --upgrade --quiet pip
                    "${VENV_DIR}/bin/pip" install --quiet -r requirements-dev.txt

                    echo "Checking Python syntax..."
                    "${VENV_DIR}/bin/python" -m py_compile app/*.py tests/*.py

                    echo "Validating Kubernetes and Ansible YAML..."
                    "${CI_TOOLS_PYTHON}" - <<'EOF'
import glob, yaml
files = sorted(glob.glob('k8s/*.yaml') + ['ansible/playbook.yml', 'ansible/notify.yml', 'ansible/requirements.yml'])
for path in files:
    with open(path, 'r', encoding='utf-8') as f:
        list(yaml.safe_load_all(f))
    print(f'OK: {path}')
EOF

                    echo "Checking Ansible playbook syntax..."
                    ansible-galaxy collection install -r ansible/requirements.yml
                    ansible-playbook -i ansible/inventory.ini ansible/playbook.yml --syntax-check
                    ansible-playbook -i ansible/inventory.ini ansible/notify.yml --syntax-check
                '''
            }
        }

        stage('Unit Tests') {
            steps {
                sh '''#!/usr/bin/env bash
                    set -euo pipefail
                    unset DATABASE_URL
                    "${VENV_DIR}/bin/python" -m unittest discover -s tests -p "test_unit.py" -v
                    "${VENV_DIR}/bin/python" -m unittest discover -s tests -p "test_step*.py" -v
                    "${CI_TOOLS_PYTHON}" -m unittest discover -s tests -p "test_step7_manifests.py" -v
                '''
            }
        }

        stage('Test (SQLite)') {
            steps {
                sh '''#!/usr/bin/env bash
                    set -euo pipefail
                    unset DATABASE_URL
                    "${VENV_DIR}/bin/pytest" -q --junitxml=reports/sqlite.xml tests
                '''
            }
        }

        stage('Test (PostgreSQL)') {
            steps {
                sh '''#!/usr/bin/env bash
                    set -euo pipefail
                    DATABASE_URL="${POSTGRES_TEST_URL_TARGET}" "${VENV_DIR}/bin/pytest" -q --junitxml=reports/postgres.xml tests
                '''
            }
        }

        stage('Build Docker Image') {
            steps {
                sh '''#!/usr/bin/env bash
                    set -euo pipefail
                    docker build -t "${IMAGE_REF}" app
                    docker build -t "${NOTIFIER_IMAGE_REF}" -f Dockerfile.notifier .
                    docker image inspect "${IMAGE_REF}" --format 'Built {{.RepoTags}} (ID: {{.Id}}, Size: {{.Size}} bytes)'
                    docker image inspect "${NOTIFIER_IMAGE_REF}" --format 'Built {{.RepoTags}} (ID: {{.Id}}, Size: {{.Size}} bytes)'
                '''
            }
        }

        stage('Security Scan (Trivy)') {
            when {
                expression { params.RUN_SECURITY_SCAN }
            }
            steps {
                sh '''#!/usr/bin/env bash
                    set -euo pipefail
                    docker run --rm \
                        -v /var/run/docker.sock:/var/run/docker.sock \
                        -v trivy-cache:/root/.cache \
                        "${TRIVY_IMAGE}" image \
                        --ignore-unfixed \
                        --vuln-type os,library \
                        --severity CRITICAL,HIGH \
                        --exit-code 0 \
                        "${IMAGE_REF}"
                '''
            }
        }

        stage('Push Image to Registry') {
            when {
                expression { params.PUSH_TO_REGISTRY && env.REGISTRY_CLEAN }
            }
            steps {
                withCredentials([usernamePassword(
                    credentialsId: 'ghcr-credentials',
                    usernameVariable: 'REG_USER',
                    passwordVariable: 'REG_PASS'
                )]) {
                    sh '''#!/usr/bin/env bash
                        set -euo pipefail
                        REG_HOST="${REGISTRY_CLEAN%%/*}"
                        TEMP_DOCKER_CONFIG="$(mktemp -d)"
                        trap 'rm -rf "${TEMP_DOCKER_CONFIG}"' EXIT
                        export DOCKER_CONFIG="${TEMP_DOCKER_CONFIG}"

                        echo "${REG_PASS}" | docker login "${REG_HOST}" -u "${REG_USER}" --password-stdin
                        docker push "${IMAGE_REF}"
                        docker push "${NOTIFIER_IMAGE_REF}"
                        docker logout "${REG_HOST}" >/dev/null 2>&1 || true
                    '''
                }
            }
        }

        stage('Deploy to Kubernetes (Ansible)') {
            when {
                expression { params.DEPLOY_TO_K8S }
            }
            steps {
                sh '''#!/usr/bin/env bash
                    set -euo pipefail
                    export PARAM_PORTAL_NAME="${PORTAL_NAME}"
                    export PARAM_NAMESPACE="${NAMESPACE}"
                    export PARAM_PUSH="${PUSH_TO_REGISTRY}"
                    "${CI_TOOLS_PYTHON}" - <<'EOF' > .ci-extra-vars.json
import json, os
data = {
    "build_image": False,
    "image_tag": os.environ["IMAGE_TAG"],
    "portal_name": os.environ["PARAM_PORTAL_NAME"],
    "namespace": os.environ["PARAM_NAMESPACE"],
}
if os.environ["PARAM_PUSH"].lower() == "true" and os.environ.get("REGISTRY_CLEAN"):
    data["registry"] = os.environ["REGISTRY_CLEAN"]
print(json.dumps(data))
EOF
                    ansible-playbook -i ansible/inventory.ini ansible/playbook.yml -e @.ci-extra-vars.json
                '''
            }
        }

        stage('Verify Health') {
            when {
                expression { params.DEPLOY_TO_K8S }
            }
            steps {
                sh '''#!/usr/bin/env bash
                    set -euo pipefail
                    kubectl --context docker-desktop --namespace "${NAMESPACE}" \
                        rollout status deployment/lost-found --timeout=120s

                    if [ "${NAMESPACE}" = "default" ]; then
                        echo "Checking ${APP_HEALTH_URL_TARGET} ..."
                        for i in $(seq 1 12); do
                            if BODY="$(curl -fsS --max-time 5 "${APP_HEALTH_URL_TARGET}" 2>/dev/null)"; then
                                echo "Health response: ${BODY}"
                                echo "${BODY}" | grep -q '"ok"' && exit 0
                            fi
                            sleep 3
                        done
                        echo "ERROR: App health endpoint did not return ok in time."
                        exit 1
                    else
                        echo "Skipping host NodePort check for non-default namespace '${NAMESPACE}'."
                    fi
                '''
            }
        }
    }

    post {
        always {
            junit allowEmptyResults: true, testResults: 'reports/*.xml'
            sh 'rm -f .ci-extra-vars.json'
        }
        success {
            script {
                if (params.DEPLOY_TO_K8S) {
                    def liveUrl = (env.APP_URL ?: 'http://localhost:30080').trim()
                    echo "================================================================"
                    echo "Pipeline succeeded for ${env.IMAGE_REF}"
                    echo "Application is live at : ${liveUrl}"
                    echo "Health endpoint        : ${liveUrl}/health"
                    echo "Rollback command       : kubectl --context docker-desktop --namespace ${params.NAMESPACE} rollout undo deployment/lost-found"
                    echo "================================================================"
                } else {
                    echo "================================================================"
                    echo "Pipeline succeeded for ${env.IMAGE_REF} (DEPLOY_TO_K8S was unchecked)."
                    echo "If deployed locally on Minikube: http://127.0.0.1:30080"
                    echo "================================================================"
                }
            }
        }
        failure {
            echo "Pipeline failed for ${env.IMAGE_REF}. Check stage logs above; test reports are attached to the build."
        }
    }
}
