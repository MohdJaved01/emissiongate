// EmissionGate as a step of a multibranch pipeline that has planned the pull request (docs/PIPELINES.md).
// Install this directory as a *global* shared library, so that its code is trusted. Then, on an agent with Docker:
//
//   emissiongate(repo: 'acme/live', plan: "${env.WORKSPACE_TMP}/plan.json", credentialsId: 'emissiongate',
//                image: 'ghcr.io/mohdjaved01/emissiongate@sha256:...', target: 'main')
//
// Run it on another agent than the one that planned: code of the pull request ran there, and could wait for the token.
// On GitLab add gitlab: 'https://gitlab.com/api/v4'; on GitHub Enterprise Server github: 'https://HOST/api/v3'.
def call(Map args) {
    if (!env.CHANGE_ID) {
        echo 'EmissionGate: this build is not of a pull request'
        return
    }
    for (name in ['repo', 'plan', 'credentialsId', 'image', 'target']) {
        if (!args[name]) {
            error "emissiongate: ${name} is missing"
        }
    }
    // A GitHub App's credential gives a token for an hour, as the password. The user name is then the App's ID.
    // The shell reads all of it from the environment. Nothing is put into the script's text.
    withCredentials([usernamePassword(
        credentialsId: args.credentialsId, usernameVariable: 'EG_USER', passwordVariable: 'EG_TOKEN')]) {
        withEnv([
            "EG_IMAGE=${args.image}",
            "EG_REPO=${args.repo}",
            "EG_TARGET=${args.target}",
            "EG_PLAN=${args.plan}",
            "EG_PR=${env.CHANGE_ID}",
            "EG_GITHUB=${args.github ?: 'https://api.github.com'}",
            "EG_GITLAB=${args.gitlab ?: ''}",
            "EG_KEEP=${env.WORKSPACE}/emissiongate-evidence",
        ]) {
            try {
                sh label: 'EmissionGate', script: libraryResource('emissiongate/gate.sh')
            } finally {
                archiveArtifacts artifacts: 'emissiongate-evidence/**', allowEmptyArchive: true
            }
        }
    }
}
