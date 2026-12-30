package infrabox

import input as api
import data.infrabox.collaborators.collaborators
import data.infrabox.projects.projects

build_collaborator([user, project]) {
    collaborators[i].project_id = project
    collaborators[i].user_id = user
}

build_project_public(project){
    projects[i].id = project
    projects[i].public = true
}

# Paths of the form builds/<build_id>/<action> that change a build. They have the same length as
# builds/<build_number>/<restart_counter> and need their own rules.
build_actions = {"restart", "abort"}

allow {
    api.method = "GET"
    api.path = ["api", "v1", "projects", project, "builds", _, "restart"]
    api.token.type = "user"
    build_collaborator([api.token.user.id, project])
}

allow {
    api.method = "GET"
    api.path = ["api", "v1", "projects", project, "builds", _, "restart"]
    api.token.type = "project"
    project = api.token.project.id
}

allow {
    api.method = "GET"
    api.path = ["api", "v1", "projects", project, "builds", _, "abort"]
    api.token.type = "user"
    build_collaborator([api.token.user.id, project])
}

allow {
    api.method = "GET"
    api.path = ["api", "v1", "projects", project, "builds", _, "abort"]
    api.token.type = "project"
    project = api.token.project.id
}

allow {
    api.method = "GET"
    api.path = ["api", "v1", "projects", project, "builds", _, "cache", "clear"]
    api.token.type = "user"
    build_collaborator([api.token.user.id, project])
}

allow {
    api.method = "GET"
    api.path = ["api", "v1", "projects", project, "builds", _, _, "state"]
    api.token.type = "user"
    build_collaborator([api.token.user.id, project])
}

allow {
    api.method = "GET"
    api.path = ["api", "v1", "projects", project, "builds", _, _, "state"]
    api.token.type = "user"
    build_project_public(project)
}

allow {
    api.method = "GET"
    api.path = ["api", "v1", "projects", project, "builds", _, _, "state"]
    api.token.type = "project"
    project = api.token.project.id
}

allow {
    api.method = "GET"
    api.path = ["api", "v1", "projects", project, "builds", _, _]
    api.token.type = "user"
    build_collaborator([api.token.user.id, project])
}

allow {
    api.method = "GET"
    api.path = ["api", "v1", "projects", project, "builds", _, last]
    not build_actions[last]
    build_project_public( project )
}

allow {
    api.method = "GET"
    api.path = ["api", "v1", "projects", project, "builds"]
    api.token.type = "project"
    api.token.project.id = project
}

allow {
    api.method = "GET"
    api.path = ["api", "v1", "projects", project, "builds"]
    build_project_public( project )
}

allow {
    api.method = "GET"
    api.path = ["api", "v1", "projects", project, "builds", _]
    api.token.type = "project"
    api.token.project.id = project
}

allow {
    api.method = "GET"
    api.path = ["api", "v1", "projects", project, "builds", _, "jobs"]
    api.token.type = "project"
    api.token.project.id = project
}

# Global token: read-only access to builds for collaborators
allow {
    api.method = "GET"
    api.path = ["api", "v1", "projects", project, "builds"]
    api.token.type = "global"
    build_collaborator([api.token.user.id, project])
}

allow {
    api.method = "GET"
    api.path = ["api", "v1", "projects", project, "builds", _]
    api.token.type = "global"
    build_collaborator([api.token.user.id, project])
}

allow {
    api.method = "GET"
    api.path = ["api", "v1", "projects", project, "builds", _, last]
    not build_actions[last]
    api.token.type = "global"
    build_collaborator([api.token.user.id, project])
}

allow {
    api.method = "GET"
    api.path = ["api", "v1", "projects", project, "builds", _, _, "state"]
    api.token.type = "global"
    build_collaborator([api.token.user.id, project])
}

allow {
    api.method = "GET"
    api.path = ["api", "v1", "projects", project, "builds", _, "jobs"]
    api.token.type = "global"
    build_collaborator([api.token.user.id, project])
}

# Global token: write operations require scope_push
allow {
    api.method = "GET"
    api.path = ["api", "v1", "projects", project, "builds", _, "restart"]
    api.token.type = "global"
    api.token.global_token.scope_push = true
    build_collaborator([api.token.user.id, project])
}

allow {
    api.method = "GET"
    api.path = ["api", "v1", "projects", project, "builds", _, "abort"]
    api.token.type = "global"
    api.token.global_token.scope_push = true
    build_collaborator([api.token.user.id, project])
}

allow {
    api.method = "GET"
    api.path = ["api", "v1", "projects", project, "builds", _, "cache", "clear"]
    api.token.type = "global"
    api.token.global_token.scope_push = true
    build_collaborator([api.token.user.id, project])
}