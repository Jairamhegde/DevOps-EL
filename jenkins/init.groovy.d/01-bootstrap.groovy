import hudson.plugins.git.BranchSpec
import hudson.plugins.git.GitSCM
import hudson.plugins.git.UserRemoteConfig
import hudson.security.FullControlOnceLoggedInAuthorizationStrategy
import hudson.security.HudsonPrivateSecurityRealm
import java.nio.file.Files
import java.nio.file.Paths
import java.nio.file.attribute.PosixFilePermissions
import java.security.SecureRandom
import jenkins.model.Jenkins
import org.jenkinsci.plugins.workflow.cps.CpsScmFlowDefinition
import org.jenkinsci.plugins.workflow.job.WorkflowJob

def instance = Jenkins.get()

// 1. Create the admin account once (never overwrites existing users on restart).
def realm = instance.getSecurityRealm()
def needsAdmin = !(realm instanceof HudsonPrivateSecurityRealm) || realm.getAllUsers().isEmpty()
if (needsAdmin) {
    def adminUser = System.getenv('JENKINS_ADMIN_USER')?.trim() ?: 'admin'
    def adminPass = System.getenv('JENKINS_ADMIN_PASSWORD')?.trim()
    def credsFile = Paths.get('/var/jenkins_home/.admin_password')

    if (!adminPass) {
        if (Files.exists(credsFile)) {
            adminPass = Files.readString(credsFile).trim()
        } else {
            def alphabet = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789'
            def rng = new SecureRandom()
            def sb = new StringBuilder()
            20.times { sb.append(alphabet.charAt(rng.nextInt(alphabet.length()))) }
            adminPass = sb.toString()
            Files.writeString(credsFile, adminPass + '\n')
            try {
                Files.setPosixFilePermissions(credsFile, PosixFilePermissions.fromString('rw-------'))
            } catch (Exception ignored) {
                // Non-POSIX filesystems ignore mode updates.
            }
        }
    }

    def privateRealm = new HudsonPrivateSecurityRealm(false)
    privateRealm.createAccount(adminUser, adminPass)
    instance.setSecurityRealm(privateRealm)

    def strategy = new FullControlOnceLoggedInAuthorizationStrategy()
    strategy.setAllowAnonymousRead(false)
    instance.setAuthorizationStrategy(strategy)
    instance.save()
    println "[bootstrap] Created admin user '${adminUser}' (password stored in /var/jenkins_home/.admin_password when generated)."
}

// 2. Pre-create the lost-found-pipeline job once pointing to Jenkinsfile (skip if user already created one).
def jobName = 'lost-found-pipeline'
if (instance.getItem(jobName) == null && instance.getItem('lost-found') == null) {
    def repoUrl = System.getenv('JENKINS_REPO_URL')?.trim() ?: '/repo'
    def scm = new GitSCM(
        [new UserRemoteConfig(repoUrl, null, null, null)],
        [new BranchSpec('*/main')],
        false,
        [],
        null,
        null,
        []
    )
    def flow = new CpsScmFlowDefinition(scm, 'Jenkinsfile')
    flow.setLightweight(true)

    def job = instance.createProject(WorkflowJob.class, jobName)
    job.setDescription('Campus Lost & Found CI/CD pipeline (auto-created by Jenkins bootstrap).')
    job.setDefinition(flow)
    job.save()
    println "[bootstrap] Created pipeline job '${jobName}' targeting ${repoUrl} (branch */main)."
}
