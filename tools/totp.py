"""Print the current TOTP code for a base32 secret (dev helper; real users use an authenticator app)."""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import kavach_platform  # noqa  (sets sys.path)
from gateway_service import totp

if __name__ == "__main__":
    print(totp(sys.argv[1]))
