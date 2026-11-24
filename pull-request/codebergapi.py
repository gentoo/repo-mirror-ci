import requests
from urllib3.util import Retry
from requests.adapters import HTTPAdapter
from typing import Generator


class TimeoutHTTPAdapter(HTTPAdapter):

    def send(self, request, **kwargs):
        timeout = kwargs.get("timeout")
        if timeout is None:
            kwargs["timeout"] = 5
        return super().send(request, **kwargs)


class CodebergAPI:
    def __init__(self, owner: str, repo: str, token: str):
        self.owner = owner
        self.repo = repo
        self.token = token

    def __enter__(self):
        self.session = requests.Session()
        retries = Retry(total=3, backoff_factor=0.5, allowed_methods=None, status_forcelist=[502, 503, 504])
        self.session.mount('https://', HTTPAdapter(max_retries=retries))

        self.session.headers.update(
            {
                "Authorization": f"token {self.token}",
                "Content-Type": "application/json",
            }
        )
        self.session.hooks = {
            "response": lambda r, *args, **kwargs: r.raise_for_status()
        }
        self.session.mount("https://", TimeoutHTTPAdapter())
        return self

    def __exit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None:
        self.session.close()

    @property
    def repos_baseurl(self) -> str:
        return f"https://codeberg.org/api/v1/repos/{self.owner}/{self.repo}"

    @property
    def orgs_baseurl(self) -> str:
        return "https://codeberg.org/api/v1/orgs"

    @property
    def teams_baseurl(self) -> str:
        return "https://codeberg.org/api/v1/teams"

    def _get_paginated(self, url, params=None, timeout=None) -> Generator[None, dict, None]:
        params = params or {}
        # The limit appears to be hard-capped at 50 on Codeberg
        params["limit"] = 50
        r = self.session.get(url, params=params, timeout=timeout)
        yield from r.json()
        if "next" not in r.links:
            return
        next_url = r.links["next"]["url"]
        while True:
            r = self.session.get(next_url, timeout=timeout)
            yield from r.json()
            if "next" not in r.links:
                break
            next_url = r.links["next"]["url"]

    def pulls(self, state="open", sort=None, page=1) -> Generator[None, dict, None]:
        """
        state must be one of: open, closed, all
        page: Page number of results to return (1-based)
        sort: one of oldest, recentupdate, recentclose, leastupdate, mostcomment, leastcomment, priority
        """
        params = {
            "state": state,
            "page": page
        }
        if sort is not None:
            params["sort"] = sort
        return self._get_paginated(f"{self.repos_baseurl}/pulls", params=params, timeout=61)

    def set_pr_title(self, pr_id: int, title: str) -> None:
        self.session.patch(f"{self.repos_baseurl}/pulls/{pr_id}", json={"title": title})

    def add_pr_labels(self, pr_id: int, labels: list[int]) -> None:
        self.session.patch(
            f"{self.repos_baseurl}/pulls/{pr_id}", json=({"labels": labels})
        )

    def labels(self) -> Generator[None, dict, None]:
        return self._get_paginated(f"{self.repos_baseurl}/labels")

    def commits(self, pr_id: int) -> Generator[None, dict, None]:
        # https://codeberg.org/api/swagger#/repository/repoGetPullRequestCommits
        return self._get_paginated(f"{self.repos_baseurl}/pulls/{pr_id}/commits")

    def commit_statuses(self, sha) -> Generator[None, dict, None]:
        # /repos/{owner}/{repo}/statuses/{sha}
        return self._get_paginated(f"{self.repos_baseurl}/statuses/{sha}")

    def commit_set_status(
        self, sha, state, description=None, target_url=None, context=None
    ):
        # /repos/{owner}/{repo}/statuses/{sha}
        body = {
            "context": context,
            "state": state,
            "description": description,
            "target_url": target_url,
        }
        self.session.post(f"{self.repos_baseurl}/statuses/{sha}", json=body)

    def files(self, pr_id: int) -> Generator[None, dict, None]:
        return self._get_paginated(f"{self.repos_baseurl}/pulls/{pr_id}/files")

    def get_comments(self, pr_id: int) -> Generator[None, dict, None]:
        return self._get_paginated(f"{self.repos_baseurl}/issues/{pr_id}/comments")

    def create_comment(self, pr_id: int, comment: str) -> None:
        self.session.post(
            f"{self.repos_baseurl}/issues/{pr_id}/comments",
            json={
                "body": comment,
            },
        )

    def delete_comment(self, comment_id: int) -> None:
        self.session.delete(f"{self.repos_baseurl}/issues/comments/{comment_id}")

    def request_review(
        self, pr_id, reviewers: list[str] = [], team_reviewers: list[str] = []
    ) -> None:
        # https://codeberg.org/api/swagger#/repository/repoCreatePullReviewRequests
        self.session.post(
            f"{self.repos_baseurl}/pulls/{pr_id}/requested_reviewers",
            json={"reviewers": reviewers, "team_reviewers": team_reviewers},
        )

    def teams(self, org: str) -> Generator[None, dict, None]:
        # https://codeberg.org/api/swagger#/organization/orgListTeams
        #
        # It *should* support pagination, but apparently it's not
        # providing the Link header to the next page. We do get the
        # X-Total-Count header which lets us work out the number of
        # pages ourselves.
        url = f"{self.orgs_baseurl}/{org}/teams/"
        params = {"limit": 100, "page": 1}
        r = self.session.get(url, params=params)
        total = int(r.headers["X-Total-Count"])
        t = r.json()
        yield from t

        count = len(t)
        while count < total:
            params["page"] += 1
            r = self.session.get(url, params=params)
            t = r.json()
            yield from t
            count += len(t)

    def create_team(self, org: str, name: str, description: str) -> dict:
        # https://codeberg.org/api/swagger#/organization/orgCreateTeam
        # The docs are buggy, see https://codeberg.org/forgejo/forgejo/issues/9881
        r = self.session.post(
            f"{self.orgs_baseurl}/{org}/teams",
            json={
                "name": name,
                "description": description,
                "includes_all_repositories": True,
                "permission": "write",
                "units": [
                    "repo.code",
                    "repo.issues",
                    "repo.pulls",
                    "repo.releases",
                    "repo.wiki",
                    "repo.ext_wiki",
                    "repo.ext_issues",
                    "repo.projects",
                    "repo.packages",
                    "repo.actions",
                ],
                "units_map": {
                    "repo.actions": "none",
                    "repo.code": "read",
                    "repo.ext_issues": "read",
                    "repo.ext_wiki": "read",
                    "repo.issues": "none",
                    "repo.packages": "none",
                    "repo.projects": "none",
                    "repo.pulls": "write",
                    "repo.releases": "none",
                    "repo.wiki": "none",
                },
                "can_create_org_repo": False,
            },
        )
        return r.json()

    def team_members(self, team_id: int) -> Generator[None, dict, None]:
        return self._get_paginated(f"{self.teams_baseurl}/{team_id}/members")

    def team_add_member(self, team_id: int, username: str) -> None:
        # https://codeberg.org/api/swagger#/organization/orgAddTeamMember
        self.session.put(f"{self.teams_baseurl}/{team_id}/members/{username}")

    def team_remove_member(self, team_id: int, username: str) -> None:
        # https://codeberg.org/api/swagger#/organization/orgRemoveTeamMember
        self.session.delete(f"{self.teams_baseurl}/{team_id}/members/{username}")

    def team_repos(self, team_id: int) -> Generator[None, dict, None]:
        # https://codeberg.org/api/swagger#/organization/orgListTeamRepos
        return self._get_paginated(f"{self.teams_baseurl}/{team_id}/repos")

    def org_members(self, org: str) -> Generator[None, dict, None]:
        return self._get_paginated(f"{self.orgs_baseurl}/{org}/members")

    def org_delete_team(self, team_id: int) -> None:
        # https://codeberg.org/api/swagger#/organization/orgDeleteTeam
        self.session.delete(f"{self.teams_baseurl}/{team_id}")

    def org_remove_member(self, org: str, username: str) -> None:
        # https://codeberg.org/api/swagger#/organization/orgDeleteMember
        self.session.delete(f"{self.orgs_baseurl}/{org}/members/{username}")
