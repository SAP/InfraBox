import eventlet
eventlet.monkey_patch()

import unittest
import sys

from xmlrunner import XMLTestRunner

from job_api_test import JobApiTest
from test_github_job_auth import GitHubJobAuthTest
from build_test import BuildTest
from job_test import JobTest
from archive_download_test import ArchiveDownloadTest
from project_test import ProjectTest
from trigger_test import TriggerTest
from test_github_trigger import GitHubTriggerTest
from tokens_test import TokensTest
from secrets_test import SecretsTest
from collaborators_test import CollaboratorsTest
from user_test import UserTest
from global_tokens_test import UserGlobalTokensTest
from mcp_auth_security_test import TestMcpAuthenticationSecurity, TestMcpProjectRouteMembership
from project_job_authorization_test import TestProjectJobAuthorization

from pyinfraboxutils.storage import storage


if __name__ == '__main__':
    storage.create_buckets()
    with open('results.xml', 'wb') as output:
        suite = unittest.TestSuite()
        #unittest.main(testRunner=xmlrunner.XMLTestRunner(output=output))
        suite.addTests(unittest.TestLoader().loadTestsFromTestCase(ProjectTest))
        suite.addTests(unittest.TestLoader().loadTestsFromTestCase(TriggerTest))
        suite.addTests(unittest.TestLoader().loadTestsFromTestCase(GitHubTriggerTest))
        suite.addTests(unittest.TestLoader().loadTestsFromTestCase(JobApiTest))
        suite.addTests(unittest.TestLoader().loadTestsFromTestCase(GitHubJobAuthTest))
        suite.addTests(unittest.TestLoader().loadTestsFromTestCase(BuildTest))
        suite.addTests(unittest.TestLoader().loadTestsFromTestCase(JobTest))
        suite.addTests(unittest.TestLoader().loadTestsFromTestCase(ArchiveDownloadTest))
        suite.addTests(unittest.TestLoader().loadTestsFromTestCase(CollaboratorsTest))
        suite.addTests(unittest.TestLoader().loadTestsFromTestCase(TokensTest))
        suite.addTests(unittest.TestLoader().loadTestsFromTestCase(SecretsTest))
        suite.addTests(unittest.TestLoader().loadTestsFromTestCase(UserTest))
        suite.addTests(unittest.TestLoader().loadTestsFromTestCase(UserGlobalTokensTest))
        suite.addTests(unittest.TestLoader().loadTestsFromTestCase(TestMcpAuthenticationSecurity))
        suite.addTests(unittest.TestLoader().loadTestsFromTestCase(TestMcpProjectRouteMembership))
        suite.addTests(unittest.TestLoader().loadTestsFromTestCase(TestProjectJobAuthorization))

        testRunner = XMLTestRunner(output=output)
        #unittest.main(testRunner = XMLTestRunner(output=output),
        #              failfast=False, buffer=False, catchbreak=False)
        ret = testRunner.run(suite).wasSuccessful()
        sys.exit(not ret)
