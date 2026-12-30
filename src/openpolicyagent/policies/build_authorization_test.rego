package infrabox

test_public_reader_cannot_abort_build {
    not authz with input as {
        "method": "GET",
        "path": ["api", "v1", "projects", "project", "builds", "build", "abort"],
        "token": user_normal_token
    } with data.infrabox.projects.projects as [{"id": "project", "public": true}]
      with data.infrabox.collaborators.collaborators as []
}

test_public_reader_cannot_restart_build {
    not authz with input as {
        "method": "GET",
        "path": ["api", "v1", "projects", "project", "builds", "build", "restart"],
        "token": user_normal_token
    } with data.infrabox.projects.projects as [{"id": "project", "public": true}]
      with data.infrabox.collaborators.collaborators as []
}

test_public_reader_can_get_build_details {
    authz with input as {
        "method": "GET",
        "path": ["api", "v1", "projects", "project", "builds", "123", "1"],
        "token": user_normal_token
    } with data.infrabox.projects.projects as [{"id": "project", "public": true}]
      with data.infrabox.collaborators.collaborators as []
}

test_project_collaborator_can_abort_build {
    authz with input as {
        "method": "GET",
        "path": ["api", "v1", "projects", "project", "builds", "build", "abort"],
        "token": user_normal_token
    } with data.infrabox.projects.projects as []
      with data.infrabox.collaborators.collaborators as [
        {"project_id": "project", "user_id": user_normal_token.user.id, "role": "Developer"}
      ]
}

test_global_reader_cannot_abort_build {
    not authz with input as {
        "method": "GET",
        "path": ["api", "v1", "projects", "project", "builds", "build", "abort"],
        "token": global_viewer_token
    } with data.infrabox.projects.projects as []
      with data.infrabox.collaborators.collaborators as [
        {"project_id": "project", "user_id": global_viewer_token.user.id, "role": "Developer"}
      ]
}

test_global_reader_on_public_project_cannot_abort_build {
    not authz with input as {
        "method": "GET",
        "path": ["api", "v1", "projects", "project", "builds", "build", "abort"],
        "token": global_viewer_token
    } with data.infrabox.projects.projects as [{"id": "project", "public": true}]
      with data.infrabox.collaborators.collaborators as [
        {"project_id": "project", "user_id": global_viewer_token.user.id, "role": "Developer"}
      ]
}

test_global_reader_can_get_build_details {
    authz with input as {
        "method": "GET",
        "path": ["api", "v1", "projects", "project", "builds", "123", "1"],
        "token": global_viewer_token
    } with data.infrabox.projects.projects as []
      with data.infrabox.collaborators.collaborators as [
        {"project_id": "project", "user_id": global_viewer_token.user.id, "role": "Developer"}
      ]
}

test_global_writer_can_abort_build {
    authz with input as {
        "method": "GET",
        "path": ["api", "v1", "projects", "project", "builds", "build", "abort"],
        "token": global_viewer_push_token
    } with data.infrabox.projects.projects as []
      with data.infrabox.collaborators.collaborators as [
        {"project_id": "project", "user_id": global_viewer_push_token.user.id, "role": "Developer"}
      ]
}
